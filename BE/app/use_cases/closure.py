"""Unit closure (plan 5.7). One parent case for the unit with a closure hold, one child case per
affected reservation, and one guest draft per child. Nothing reaches a guest before a person
approves the draft; approval marks the child's guest task done and settles the child, and when
every child is settled the parent is proposed for closure."""

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db import chat_repo
from app.adapters.db.models import (
    Message,
    OutboundMessage,
    Reservation,
    TaskRow,
    Ticket,
    TicketEventRow,
    Unit,
)
from app.adapters.db.ticket_store import PostgresTicketStore
from app.adapters.db.unit_availability import PostgresUnitAvailability
from app.agent.guard import reply_problem
from app.domain.enums import (
    CLOSED_STATUSES,
    CreatedBy,
    EventActor,
    HoldKind,
    HoldPlacer,
    MessageRole,
    OutboundStatus,
    Priority,
    Scope,
    TaskKind,
    TaskStatus,
    TicketEventKind,
    TicketStatus,
)
from app.domain.playbook import Playbook
from app.domain.reconcile import (
    Command,
    CreateCase,
    LinkCase,
    ProposeClose,
    SetFacts,
    UpdateCase,
    UpdateTask,
)
from app.domain.tasks import TaskSpec
from app.ports.availability import HoldExists
from app.ports.llm import LLM, LLMError
from app.ports.notifier import NotificationIn
from app.use_cases.guest_owner import assign_guest_owners

PARENT_TEAM = "property_management"
CHILD_TEAM = "guest_comms"
SETTLED = CLOSED_STATUSES | {TicketStatus.close_proposed}
CLOSURE_SYSTEM = "You write short, calm notices to hotel guests. Plain sentences, no promises."


class UnitNotFound(LookupError):
    pass


class InvalidClosureDates(ValueError):
    pass


class ClosureHoldConflict(Exception):
    """The unit already has an open hold for a case."""


class OutboundNotFound(LookupError):
    pass


class OutboundDecided(ValueError):
    """The draft was already sent or rejected."""


class GuestTextRefused(ValueError):
    """The text must not reach a guest; carries the guard's reason."""


class ClosureDraft(BaseModel):
    text: str


@dataclass(frozen=True)
class ClosureResult:
    parent_ticket_id: uuid.UUID
    hold_id: uuid.UUID
    child_ticket_ids: list[uuid.UUID]
    outbound_ids: list[uuid.UUID]
    notifications: list[NotificationIn] = field(default_factory=list)


def _options(playbook: Playbook) -> str:
    return " ".join(playbook.unit_closure.guest_options)


async def _draft(
    llm: LLM,
    playbook: Playbook,
    *,
    unit_name: str,
    start: date,
    end: date,
    reason: str,
    language: str,
    guest_name: str,
) -> str:
    """A strong-tier draft that must contain the playbook options verbatim; otherwise the
    deterministic text (reason only when the guard accepts it) is used."""
    options = _options(playbook)
    prompt = (
        f"Write a short message to the hotel guest {guest_name}. Language code: {language}. "
        f"Unit {unit_name} is unavailable from {start.isoformat()} to {end.isoformat()} "
        f"because: {reason}. End the message with these words exactly: {options} "
        "Do not name amounts, refunds, times, promises, internal ids or teams."
    )
    text = ""
    try:
        out = await llm.generate_json(
            tier="strong", system=CLOSURE_SYSTEM, prompt=prompt, schema=ClosureDraft, timeout_s=15
        )
        text = out.value.text.strip()
    except LLMError:
        text = ""
    if text and options in text and reply_problem(text, playbook) is None:
        return text
    period = f"{start.isoformat()} to {end.isoformat()}"
    base = f"Your stay is affected by a change to your unit from {period}."
    if reason and reply_problem(reason, playbook) is None:
        base = f"Your unit {unit_name} is unavailable from {period}: {reason}."
    return f"{base} {options}"


async def close_unit(
    db: AsyncSession,
    *,
    llm: LLM,
    playbook: Playbook,
    unit_id: str,
    start: date,
    end: date,
    reason: str,
    manager_id: uuid.UUID,
    now: datetime,
) -> ClosureResult:
    if end <= start:
        raise InvalidClosureDates("end must be after start")
    unit = await db.get(Unit, unit_id)
    if unit is None:
        raise UnitNotFound(unit_id)
    reason = reason.strip()
    title = f"Unit closure: {unit.name} {start.isoformat()}–{end.isoformat()}"
    store = PostgresTicketStore(db)

    parent_spec = CreateCase(
        case_type_id=None,
        title=title,
        summary=reason,
        scope=Scope.unit,
        team=PARENT_TEAM,
        priority=Priority.high,
        tasks=[
            TaskSpec(
                team=PARENT_TEAM,
                kind=TaskKind.approval,
                title="Confirm the closure and release the hold when it ends",
                blocks_closure=True,
                priority=Priority.high,
            )
        ],
        unit_ids=[unit_id],
        cause="Unit closed by manager",
    )
    parent = await store.apply(
        [parent_spec], now, EventActor.human, manager_id, CreatedBy.manager_event
    )
    parent_id = parent.created[0]

    try:
        hold = await PostgresUnitAvailability(db).place_hold(
            unit_id=unit_id,
            ticket_id=parent_id,
            kind=HoldKind.closure,
            reason=reason or title,
            placed_by=HoldPlacer.human,
            now=now,
        )
    except HoldExists as exc:
        raise ClosureHoldConflict(str(exc)) from exc

    affected = list(
        (
            await db.execute(
                sa.select(Reservation)
                .where(
                    Reservation.unit_id == unit_id,
                    Reservation.check_in < end,
                    Reservation.check_out > start,
                    Reservation.status != "cancelled",
                )
                .order_by(Reservation.check_in, Reservation.id)
            )
        ).scalars()
    )
    if not affected:
        await store.apply(
            [
                UpdateCase(
                    ticket_id=parent_id, note="No affected reservations", cause="Closure checked"
                )
            ],
            now,
            EventActor.human,
            manager_id,
        )
        return ClosureResult(parent_id, hold.id, [], [])

    child_specs: list[Command] = [
        CreateCase(
            case_type_id=None,
            title=f"Guest notice: {title}",
            summary=reason,
            scope=Scope.reservation,
            team=CHILD_TEAM,
            priority=Priority.high,
            tasks=[
                TaskSpec(
                    team=CHILD_TEAM,
                    kind=TaskKind.guest_contact,
                    title="Tell the guest about the unit closure",
                    blocks_closure=True,
                    priority=Priority.high,
                )
            ],
            reservation_ids=[r.id for r in affected],
            unit_ids=[unit_id],
            cause="Affected by unit closure",
        )
        for r in affected
    ]
    children = await store.apply(child_specs, now, EventActor.human, manager_id)
    child_ids = list(children.created)
    owner_items = await assign_guest_owners(db, child_ids, now=now)
    await store.apply(
        [LinkCase(parent=parent_id, child_ticket_id=c) for c in child_ids],
        now,
        EventActor.human,
        manager_id,
    )

    outbound_ids: list[uuid.UUID] = []
    for reservation, child_id in zip(affected, child_ids, strict=True):
        ctx = await chat_repo.reservation_context(db, reservation.id)
        text = await _draft(
            llm,
            playbook,
            unit_name=unit.name,
            start=start,
            end=end,
            reason=reason,
            language=ctx.language,
            guest_name=ctx.guest_first_name,
        )
        row = OutboundMessage(
            id=uuid.uuid4(),
            ticket_id=child_id,
            reservation_id=reservation.id,
            text=text,
            status=OutboundStatus.draft,
            created_at=now,
        )
        db.add(row)
        outbound_ids.append(row.id)
    await db.flush()
    return ClosureResult(parent_id, hold.id, child_ids, outbound_ids, owner_items)


async def approve_outbound(
    db: AsyncSession,
    *,
    outbound_id: uuid.UUID,
    playbook: Playbook,
    person_id: uuid.UUID,
    now: datetime,
    edited_text: str | None = None,
) -> tuple[OutboundMessage, Message]:
    row = await db.get(OutboundMessage, outbound_id)
    if row is None:
        raise OutboundNotFound(str(outbound_id))
    if row.status is not OutboundStatus.draft:
        raise OutboundDecided(row.status.value)
    text = (edited_text if edited_text is not None else row.text).strip()
    if not text:
        raise GuestTextRefused("empty")
    problem = reply_problem(text, playbook)
    if problem is not None:
        raise GuestTextRefused(problem)

    conversation = await chat_repo.ticket_conversation(
        db, row.ticket_id, now, create=True, reservation_id=row.reservation_id
    )
    if conversation is None:
        raise ValueError(f"Ticket {row.ticket_id} has no reservation to send the notice to")
    message = await chat_repo.add_message(
        db,
        conversation_id=conversation.id,
        role=MessageRole.human,
        text=text,
        at=now,
        llm_meta={"kind": "closure_notice", "outbound_id": str(row.id)},
    )
    row.text = text
    row.status = OutboundStatus.sent
    row.decided_by = person_id
    row.decided_at = now
    db.add(
        TicketEventRow(
            ticket_id=row.ticket_id,
            at=now,
            actor=EventActor.human,
            actor_user_id=person_id,
            kind=TicketEventKind.outbound_sent,
            cause="Closure notice sent to the guest",
            data={"outbound_id": str(row.id), "message_id": str(message.id)},
        )
    )
    guest_tasks = (
        (
            await db.execute(
                sa.select(TaskRow.id).where(
                    TaskRow.ticket_id == row.ticket_id,
                    TaskRow.kind == TaskKind.guest_contact,
                    TaskRow.status.not_in([TaskStatus.done, TaskStatus.cancelled]),
                )
            )
        )
        .scalars()
        .all()
    )
    store = PostgresTicketStore(db)
    commands: list = [SetFacts(ticket_id=row.ticket_id, guest_informed=True, cause="Guest told")]
    commands += [
        UpdateTask(
            ticket_id=row.ticket_id,
            task_id=task_id,
            status=TaskStatus.done,
            note="Guest notified",
            cause="Closure notice sent",
        )
        for task_id in guest_tasks
    ]
    commands.append(
        ProposeClose(
            ticket_id=row.ticket_id, outcome="propose", note="Guest notified of the unit closure"
        )
    )
    await store.apply(commands, now, EventActor.human, person_id)
    await settle_parent(db, row.ticket_id, person_id, now)
    return row, message


async def reject_outbound(
    db: AsyncSession, *, outbound_id: uuid.UUID, person_id: uuid.UUID, now: datetime
) -> OutboundMessage:
    row = await db.get(OutboundMessage, outbound_id)
    if row is None:
        raise OutboundNotFound(str(outbound_id))
    if row.status is not OutboundStatus.draft:
        raise OutboundDecided(row.status.value)
    row.status = OutboundStatus.rejected
    row.decided_by = person_id
    row.decided_at = now
    db.add(
        TicketEventRow(
            ticket_id=row.ticket_id,
            at=now,
            actor=EventActor.human,
            actor_user_id=person_id,
            kind=TicketEventKind.outbound_rejected,
            cause="Closure notice rejected; a colleague writes to the guest",
            data={"outbound_id": str(row.id)},
        )
    )
    await db.flush()
    return row


async def settle_parent(
    db: AsyncSession, child_id: uuid.UUID, person_id: uuid.UUID | None, now: datetime
) -> uuid.UUID | None:
    """When every child of the parent is settled (closed or proposed), proposes the parent for
    closure. Returns the parent id when it was proposed."""
    child = await db.get(Ticket, child_id)
    if child is None or child.parent_id is None:
        return None
    parent = await db.get(Ticket, child.parent_id)
    if parent is None or parent.status in SETTLED:
        return None
    siblings = (
        (await db.execute(sa.select(Ticket.status).where(Ticket.parent_id == parent.id)))
        .scalars()
        .all()
    )
    if not siblings or any(s not in SETTLED for s in siblings):
        return None
    await PostgresTicketStore(db).apply(
        [
            ProposeClose(
                ticket_id=parent.id,
                outcome="propose",
                note="All affected reservations are settled",
            )
        ],
        now,
        EventActor.human,
        person_id,
    )
    return parent.id
