"""Closing a case: the guest is told, the closure rule is checked, and staff confirm or reject.

Agent-owned guest conversations get one calm status sentence through the guard. A case with no
open blocking work and a confirmed fix is proposed for closure: low priority cases the agent may
resolve alone are resolved, every other case waits for a person (`close_proposed`)."""

import uuid
from dataclasses import dataclass, field
from datetime import datetime

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db import chat_repo
from app.adapters.db.models import Conversation, Message, Ticket, TicketEventRow, User
from app.adapters.db.ticket_store import PostgresTicketStore
from app.agent.guard import reply_problem
from app.domain.auth import Role
from app.domain.enums import (
    ConversationOwner,
    EventActor,
    MessageRole,
    Priority,
    TaskKind,
    TaskStatus,
    TicketEventKind,
    TicketStatus,
)
from app.domain.playbook import Playbook
from app.domain.reconcile import ProposeClose, SetFacts, UpdateTask
from app.domain.tasks import Case
from app.ports.llm import LLM, LLMError
from app.ports.notifier import NotificationIn, Notifier, PendingDelivery

WORK_KINDS = frozenset({TaskKind.fix, TaskKind.cleaning})


class TicketConflict(Exception):
    """The request contradicts the case's state; the API answers 409 with the message."""


class GuestUpdate(BaseModel):
    text: str


class ResolutionNote(BaseModel):
    note: str


@dataclass
class Outcome:
    """What a closing step produced; the caller commits, publishes and delivers it."""

    ticket_ids: set[uuid.UUID] = field(default_factory=set)
    messages: list[tuple[uuid.UUID, Message]] = field(default_factory=list)
    deliveries: list[PendingDelivery] = field(default_factory=list)


def add_event(
    db: AsyncSession,
    ticket_id: uuid.UUID,
    kind: TicketEventKind,
    cause: str,
    *,
    now: datetime,
    actor: EventActor,
    user_id: uuid.UUID | None = None,
    task_id: uuid.UUID | None = None,
    data: dict | None = None,
) -> None:
    db.add(
        TicketEventRow(
            id=uuid.uuid4(),
            ticket_id=ticket_id,
            task_id=task_id,
            at=now,
            actor=actor,
            actor_user_id=user_id,
            kind=kind,
            cause=cause,
            data=data or {},
        )
    )


async def staff_recipients(db: AsyncSession) -> list[User]:
    return list(
        (await db.execute(sa.select(User).where(User.role.in_((Role.specialist, Role.manager)))))
        .scalars()
        .all()
    )


async def notify_staff(
    db: AsyncSession,
    notifier: Notifier | None,
    *,
    kind: str,
    title: str,
    body: str,
    ticket_id: uuid.UUID,
    now: datetime,
) -> list[PendingDelivery]:
    if notifier is None:
        return []
    items = [
        NotificationIn(
            user_id=u.id,
            kind=kind,
            title=title,
            body=body,
            link=f"/board?ticket={ticket_id}",
            ticket_id=ticket_id,
        )
        for u in await staff_recipients(db)
    ]
    return await notifier.record(db, items, now=now) if items else []


async def set_ticket_status(
    db: AsyncSession,
    ticket_id: uuid.UUID,
    *,
    status: TicketStatus,
    note: str | None,
    now: datetime,
    actor: EventActor,
    user_id: uuid.UUID | None,
) -> None:
    """Manual status change by staff. `resolved` needs a note and no active unit hold."""
    ticket = await db.get(Ticket, ticket_id)
    if ticket is None:
        raise TicketConflict("Ticket not found")
    if status is TicketStatus.resolved:
        text = (note or ticket.resolution_note or "").strip()
        if not text:
            raise TicketConflict("A resolution note is required")
        case = await PostgresTicketStore(db).get_case(ticket_id)
        if case is not None and case.has_active_hold:
            raise TicketConflict("The unit hold is not released")
        ticket.resolution_note = text
        ticket.status = TicketStatus.resolved
        ticket.closed_at = now
        ticket.updated_at = now
        add_event(
            db, ticket_id, TicketEventKind.closed, text, now=now, actor=actor, user_id=user_id
        )
        return
    if ticket.status is status:
        return
    old = ticket.status
    ticket.status = status
    ticket.updated_at = now
    add_event(
        db,
        ticket_id,
        TicketEventKind.status_changed,
        f"Status: {old.value} -> {status.value}",
        now=now,
        actor=actor,
        user_id=user_id,
    )


async def _tell_guest(
    db: AsyncSession,
    ticket: Ticket,
    case: Case,
    *,
    llm: LLM,
    playbook: Playbook,
    now: datetime,
    out: Outcome,
) -> bool:
    """True when the guest is told (or there is no guest to tell). A human-owned chat stays
    with the person."""
    if ticket.conversation_id is None:
        return True
    conv = await db.get(Conversation, ticket.conversation_id)
    if conv is None:
        return True
    if conv.owner is not ConversationOwner.agent:
        return False
    prompt = (
        "Write ONE short sentence telling the guest that the team reports their request as fixed "
        "and asking them to tell us if anything is still wrong. Do NOT say the case is closed. "
        f"Language code: {conv.language}. Do not name amounts, times, promises, "
        f"internal ids or teams. Request: {case.title}."
    )
    try:
        result = await llm.generate_json(
            tier="lite",
            system="You write short, calm status updates for hotel guests.",
            prompt=prompt,
            schema=GuestUpdate,
            timeout_s=8,
        )
    except LLMError:
        return False
    text = result.value.text.strip()
    if not text or reply_problem(text, playbook):
        return False
    message = await chat_repo.add_message(
        db,
        conversation_id=conv.id,
        role=MessageRole.agent,
        text=text,
        at=now,
        llm_meta={"kind": "status_update", "model": result.model},
    )
    out.messages.append((conv.id, message))
    out.ticket_ids.add(ticket.id)
    return True


async def _resolution_note(db: AsyncSession, ticket: Ticket, case: Case, llm: LLM) -> str:
    if (ticket.resolution_note or "").strip():
        return ticket.resolution_note or ""
    fallback = f"Fixed: {case.title}"
    try:
        result = await llm.generate_json(
            tier="lite",
            system="You write one-line case closing notes for an internal hotel operations board.",
            prompt=(
                "Write ONE short English sentence stating how this case was resolved. "
                f"Case: {case.title}. Problem: {case.problem or case.title}."
            ),
            schema=ResolutionNote,
            timeout_s=8,
        )
    except LLMError:
        return fallback
    return result.value.note.strip() or fallback


async def propose_resolution(
    db: AsyncSession,
    ticket_id: uuid.UUID,
    *,
    llm: LLM,
    playbook: Playbook,
    notifier: Notifier | None,
    now: datetime,
) -> Outcome:
    """Advances an open case toward closure as far as the facts allow, then proposes it."""
    out = Outcome()
    store = PostgresTicketStore(db)
    case = await store.get_case(ticket_id)
    ticket = await db.get(Ticket, ticket_id)
    if case is None or ticket is None or not case.is_open:
        return out
    if case.status is TicketStatus.close_proposed:
        return out

    commands: list = []
    fix_tasks = [t for t in case.tasks if t.kind in WORK_KINDS]
    fix_open = [t for t in fix_tasks if t.is_open]
    fix_done = bool(fix_tasks) and not fix_open
    if fix_done and case.fix_confirmed_at is None:
        commands.append(
            SetFacts(ticket_id=ticket_id, fix_confirmed=True, cause="All fix tasks done")
        )
    if case.fix_confirmed_at is None and not fix_done:
        await _apply(store, commands, now)
        return out

    contact = next((t for t in case.tasks if t.kind is TaskKind.guest_contact and t.is_open), None)
    if case.guest_informed_at is None:
        told = await _tell_guest(db, ticket, case, llm=llm, playbook=playbook, now=now, out=out)
        if not told:
            await _apply(store, commands, now)
            return out
        commands.append(SetFacts(ticket_id=ticket_id, guest_informed=True, cause="Guest told"))
    if contact is not None:
        commands.append(
            UpdateTask(
                ticket_id=ticket_id,
                task_id=contact.id,
                status=TaskStatus.done,
                note="The guest was told the outcome",
                cause="Guest told",
            )
        )
    contact_id = contact.id if contact is not None else None
    others_open = [t for t in case.tasks if t.blocks_closure and t.is_open and t.id != contact_id]
    if others_open:
        await _apply(store, commands, now)
        return out

    case_type = next((c for c in playbook.case_types if c.id == case.case_type), None)
    alone = (
        case.priority is Priority.low
        and case_type is not None
        and case_type.agent_may_resolve
        and not case.has_active_hold
    )
    note = await _resolution_note(db, ticket, case, llm)
    commands.append(
        ProposeClose(ticket_id=ticket_id, outcome="resolve" if alone else "propose", note=note)
    )
    await _apply(store, commands, now)
    out.ticket_ids.add(ticket_id)
    await db.flush()
    await db.refresh(ticket)
    if ticket.status is TicketStatus.close_proposed:
        out.deliveries += await notify_staff(
            db,
            notifier,
            kind="close_proposed",
            title=f"Close proposed: ARB-{case.number}",
            body=case.title,
            ticket_id=ticket_id,
            now=now,
        )
    if ticket.status in (TicketStatus.resolved_by_agent, TicketStatus.close_proposed):
        await _propose_parent(db, ticket, store, now=now, notifier=notifier, out=out)
    return out


async def _apply(store: PostgresTicketStore, commands: list, now: datetime) -> None:
    if commands:
        await store.apply(commands, now, actor=EventActor.agent)


async def _propose_parent(
    db: AsyncSession,
    ticket: Ticket,
    store: PostgresTicketStore,
    *,
    now: datetime,
    notifier: Notifier | None,
    out: Outcome,
) -> None:
    """When every linked child case is closed, the parent is proposed for closure."""
    if ticket.parent_id is None:
        return
    parent = await db.get(Ticket, ticket.parent_id)
    if parent is None or parent.status in (
        TicketStatus.resolved,
        TicketStatus.resolved_by_agent,
        TicketStatus.close_proposed,
    ):
        return
    siblings = (
        (await db.execute(sa.select(Ticket).where(Ticket.parent_id == parent.id))).scalars().all()
    )
    closed = (TicketStatus.resolved, TicketStatus.resolved_by_agent)
    if not siblings or any(s.status not in closed for s in siblings):
        return
    await store.apply(
        [
            ProposeClose(
                ticket_id=parent.id,
                outcome="propose",
                note="All linked cases are done",
            )
        ],
        now,
        actor=EventActor.agent,
    )
    out.ticket_ids.add(parent.id)
    out.deliveries += await notify_staff(
        db,
        notifier,
        kind="close_proposed",
        title=f"Close proposed: ARB-{parent.number}",
        body=parent.title,
        ticket_id=parent.id,
        now=now,
    )


async def confirm_close(
    db: AsyncSession,
    ticket_id: uuid.UUID,
    *,
    note: str,
    now: datetime,
    user_id: uuid.UUID,
) -> None:
    ticket = await db.get(Ticket, ticket_id)
    if ticket is None:
        raise TicketConflict("Ticket not found")
    if ticket.status is not TicketStatus.close_proposed:
        raise TicketConflict("The case is not waiting for a close confirmation")
    await set_ticket_status(
        db,
        ticket_id,
        status=TicketStatus.resolved,
        note=note,
        now=now,
        actor=EventActor.human,
        user_id=user_id,
    )


async def reject_close(
    db: AsyncSession,
    ticket_id: uuid.UUID,
    *,
    reason: str,
    now: datetime,
    user_id: uuid.UUID,
) -> None:
    ticket = await db.get(Ticket, ticket_id)
    if ticket is None:
        raise TicketConflict("Ticket not found")
    if ticket.status is not TicketStatus.close_proposed:
        raise TicketConflict("The case is not waiting for a close confirmation")
    add_event(
        db,
        ticket_id,
        TicketEventKind.status_changed,
        f"Close rejected: {reason}",
        now=now,
        actor=EventActor.human,
        user_id=user_id,
    )
    ticket.status = TicketStatus.in_progress
    ticket.updated_at = now


def publish_outcome(hub, out: Outcome) -> None:
    """Hub events after commit: board cards and any guest messages posted."""
    for ticket_id in out.ticket_ids:
        hub.publish("board", {"type": "ticket", "ticket_id": str(ticket_id)})
    for conversation_id, message in out.messages:
        hub.publish(
            f"conversation:{conversation_id}",
            {
                "type": "message",
                "message": {
                    "id": str(message.id),
                    "role": message.role.value,
                    "text": message.text,
                    "at": message.at.isoformat(),
                },
            },
        )
