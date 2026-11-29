"""Field work: assignment mail (plan 5.3), a technician's reply on a task (plan 5.5), and the
task view behind the link. Replies go through the same closing path as every other fact."""

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import (
    Guest,
    Reservation,
    TaskRow,
    Ticket,
    TicketReservation,
    TicketUnit,
    Unit,
    User,
)
from app.adapters.db.ticket_store import PostgresTicketStore
from app.auth.field_links import sign_field_link
from app.config import get_settings
from app.domain.auth import Role
from app.domain.enums import EventActor, TaskStatus, TicketEventKind, TicketStatus
from app.domain.playbook import Playbook
from app.domain.reconcile import Command, UpdateTask
from app.domain.tasks import Case, Task, lead_task
from app.ports.classifier import Classifier
from app.ports.clock import Clock
from app.ports.llm import LLM
from app.ports.notifier import NotificationIn, Notifier
from app.use_cases.resolution import (
    Outcome,
    TicketConflict,
    add_event,
    notify_staff,
    propose_resolution,
)

FieldReplyKind = Literal["fixed", "cannot_fix", "note"]


class FieldReplyIn(BaseModel):
    kind: FieldReplyKind
    note: str = ""


class FieldTaskView(BaseModel):
    ticket_number: int
    title: str
    what: str
    priority: str
    priority_reason: str | None
    unit_names: list[str]
    address: str | None
    access_notes: str | None
    guest_first_name: str | None
    check_out: str | None
    task_id: str
    task_title: str
    task_status: TaskStatus
    finished: bool


@dataclass
class ReplyResult:
    status: TicketStatus
    ticket_number: int
    outcome: Outcome = field(default_factory=Outcome)


def _mail_body(
    ticket: Ticket,
    *,
    units: list[Unit],
    guest_first: str | None,
    check_out: str | None,
    link: str,
) -> str:
    unit = units[0] if units else None
    lines = [
        f"What: {ticket.problem or ticket.title}",
        f"Where: {unit.name if unit else 'unknown unit'}"
        + (f", {unit.address}" if unit and unit.address else ""),
        f"Access: {unit.access_notes}" if unit and unit.access_notes else "Access: see task link",
        f"Urgency: {ticket.priority.value}"
        + (f" ({ticket.priority_reason})" if ticket.priority_reason else ""),
        f"Guest: {guest_first or 'guest'}" + (f", checks out {check_out}" if check_out else ""),
        "",
        f"Open your task: {link}",
    ]
    return "\n".join(lines)


async def assignment_items(
    db: AsyncSession, task_ids: list[uuid.UUID], *, now: datetime
) -> list[NotificationIn]:
    """One mail per assigned task to its assignee, with the signed link (plan 5.3).

    A task that is mailed now waits for the assignee's reply, so the ticket shows `waiting`."""
    if not task_ids:
        return []
    base = get_settings().app_base_url.rstrip("/")
    items: list[NotificationIn] = []
    waiting: list[Command] = []
    for task_id in task_ids:
        task = await db.get(TaskRow, task_id)
        if task is None or task.assignee_user_id is None:
            continue
        user = await db.get(User, task.assignee_user_id)
        ticket = await db.get(Ticket, task.ticket_id)
        if user is None or ticket is None or not user.email:
            continue
        units = await _units(db, ticket.id)
        guest_first, check_out = await _guest_context(db, ticket.id)
        link = f"{base}/f/{sign_field_link(ticket.id, user.id)}"
        items.append(
            NotificationIn(
                user_id=user.id,
                kind="assignment",
                title=f"[ARB-{ticket.number}] {ticket.priority.value.upper()} · {ticket.title}"
                + (f" · {units[0].name}" if units else ""),
                body=_mail_body(
                    ticket,
                    units=units,
                    guest_first=guest_first,
                    check_out=check_out,
                    link=link,
                ),
                link=link,
                ticket_id=ticket.id,
                email=True,
                recipient_email=user.email,
            )
        )
        if task.status is TaskStatus.todo:
            waiting.append(
                UpdateTask(
                    ticket_id=ticket.id,
                    task_id=task.id,
                    status=TaskStatus.waiting,
                    waiting_on=f"Reply from {user.name}",
                    cause=f"Task mailed to {user.name}",
                )
            )
    if waiting:
        await PostgresTicketStore(db).apply(waiting, now, actor=EventActor.system)
    return items


async def _units(db: AsyncSession, ticket_id: uuid.UUID) -> list[Unit]:
    return list(
        (
            await db.execute(
                sa.select(Unit)
                .join(TicketUnit, TicketUnit.unit_id == Unit.id)
                .where(TicketUnit.ticket_id == ticket_id)
                .order_by(Unit.name)
            )
        )
        .scalars()
        .all()
    )


async def _guest_context(db: AsyncSession, ticket_id: uuid.UUID) -> tuple[str | None, str | None]:
    """Only the first name and the check-out date reach a technician (privacy)."""
    row = (
        await db.execute(
            sa.select(Guest.name, Reservation.check_out)
            .join(Reservation, Reservation.guest_id == Guest.id)
            .join(TicketReservation, TicketReservation.reservation_id == Reservation.id)
            .where(TicketReservation.ticket_id == ticket_id)
            .order_by(Reservation.check_out)
            .limit(1)
        )
    ).first()
    if row is None:
        return None, None
    first = row[0].split()[0] if row[0] else None
    return first, row[1].isoformat()


async def assign_lead_task(
    db: AsyncSession,
    ticket_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    now: datetime,
    actor_user_id: uuid.UUID,
) -> list[uuid.UUID]:
    """Puts the lead task of the case in a field user's hands. Raises ValueError for a user who
    cannot take it, TicketConflict when nothing is open to assign."""
    user = await db.get(User, user_id)
    if user is None or user.role is not Role.field:
        raise ValueError("The assignee must be a field user")
    case = await PostgresTicketStore(db).get_case(ticket_id)
    if case is None:
        raise TicketConflict("Ticket not found")
    lead = lead_task(case)
    if lead is None or not lead.is_open:
        raise TicketConflict("No open task to assign")
    if user.team != lead.team:
        raise ValueError("The assignee is not on the task's team")
    row = await db.get(TaskRow, lead.id)
    if row is None:
        raise TicketConflict("Task not found")
    row.assignee_user_id = user.id
    row.assignee_name = user.name
    row.assignee_ref = None
    row.updated_at = now
    add_event(
        db,
        ticket_id,
        TicketEventKind.assigned,
        f"Assigned to {user.name}",
        now=now,
        actor=EventActor.human,
        user_id=actor_user_id,
        task_id=row.id,
        data={"assignee": user.name, "user_id": str(user.id)},
    )
    await db.flush()
    return [row.id]


async def my_task(db: AsyncSession, ticket_id: uuid.UUID, user_id: uuid.UUID) -> TaskRow | None:
    """The task of this ticket the user is assigned to: open first, else the latest finished."""
    rows = (
        (
            await db.execute(
                sa.select(TaskRow)
                .where(TaskRow.ticket_id == ticket_id, TaskRow.assignee_user_id == user_id)
                .order_by(TaskRow.seq)
            )
        )
        .scalars()
        .all()
    )
    open_rows = [r for r in rows if r.status not in (TaskStatus.done, TaskStatus.cancelled)]
    if open_rows:
        return open_rows[0]
    return rows[-1] if rows else None


async def field_task_view(db: AsyncSession, ticket_id: uuid.UUID, task: TaskRow) -> FieldTaskView:
    ticket = await db.get(Ticket, ticket_id)
    if ticket is None:
        raise TicketConflict("Ticket not found")
    units = await _units(db, ticket_id)
    guest_first, check_out = await _guest_context(db, ticket_id)
    unit = units[0] if units else None
    return FieldTaskView(
        ticket_number=ticket.number,
        title=ticket.title,
        what=ticket.problem or ticket.title,
        priority=ticket.priority.value,
        priority_reason=ticket.priority_reason,
        unit_names=[u.name for u in units],
        address=unit.address if unit else None,
        access_notes=unit.access_notes if unit else None,
        guest_first_name=guest_first,
        check_out=check_out,
        task_id=str(task.id),
        task_title=task.title,
        task_status=task.status,
        finished=task.status in (TaskStatus.done, TaskStatus.cancelled),
    )


async def _ingest_note(
    db: AsyncSession,
    *,
    case: Case,
    task: Task,
    actor_name: str,
    actor_user_id: uuid.UUID | None,
    label: str,
    text: str,
    clock: Clock,
    playbook: Playbook,
    llm: LLM,
    classifier: Classifier,
    notifier: Notifier | None,
) -> bool:
    """Runs the reply through ingest as a technician_note of the assignee. False on failure.

    Imported here: ingest_event imports this module for assignment mail."""
    from app.domain.events import EventKind, NormalizedEvent
    from app.use_cases.ingest_event import ingest_event

    if notifier is None:
        return False
    event = NormalizedEvent(
        at=clock.now(),
        kind=EventKind.technician_note,
        source=actor_name,
        text=f"{label}: {text}" if text else label,
        actor_ref=str(actor_user_id) if actor_user_id else None,
        actor_team=task.team,
        reservation_id=case.reservation_ids[0] if case.reservation_ids else None,
        unit_id=case.unit_ids[0] if case.unit_ids else None,
        ticket_id=case.id,
    )
    try:
        await ingest_event(
            db,
            event,
            clock=clock,
            playbook=playbook,
            llm=llm,
            classifier=classifier,
            notifier=notifier,
        )
    except Exception:  # noqa: BLE001 - the deterministic path below still applies the fact
        await db.rollback()
        return False
    return True


async def apply_field_reply(
    db: AsyncSession,
    *,
    ticket_id: uuid.UUID,
    task_id: uuid.UUID,
    actor_name: str,
    actor_user_id: uuid.UUID | None,
    kind: FieldReplyKind,
    note: str,
    llm: LLM,
    classifier: Classifier,
    clock: Clock,
    playbook: Playbook,
    notifier: Notifier | None,
    now: datetime,
) -> ReplyResult:
    """Records the reply as a note (actor field), then applies the fact it states.

    fixed: the task is done and the closing path runs. cannot_fix: the task waits and staff
    hear about it. note: the note is kept on the case only."""
    store = PostgresTicketStore(db)
    case = await store.get_case(ticket_id)
    if case is None:
        raise TicketConflict("Ticket not found")
    task = next((t for t in case.tasks if t.id == task_id), None)
    if task is None:
        raise TicketConflict("Task not found")
    if not task.is_open:
        raise TicketConflict("This task is already finished")
    text = note.strip()
    labels = {"fixed": "Fixed on site", "cannot_fix": "Cannot fix on site", "note": "Note"}
    add_event(
        db,
        ticket_id,
        TicketEventKind.note,
        f"{actor_name}: {labels[kind]}" + (f" - {text}" if text else ""),
        now=now,
        actor=EventActor.field,
        user_id=actor_user_id,
        task_id=task_id,
    )
    # The note is committed before the LLM ingest so a model failure cannot lose it.
    await db.commit()
    await _ingest_note(
        db,
        case=case,
        task=task,
        actor_name=actor_name,
        actor_user_id=actor_user_id,
        label=labels[kind],
        text=text,
        clock=clock,
        playbook=playbook,
        llm=llm,
        classifier=classifier,
        notifier=notifier,
    )
    # The button fact is authoritative; ingest may already have moved the task.
    number = case.number
    case = await store.get_case(ticket_id)
    task = next((t for t in case.tasks if t.id == task_id), None) if case else None
    task_open = task is not None and task.is_open
    out = Outcome()
    if kind == "cannot_fix":
        if task_open:
            await store.apply(
                [
                    UpdateTask(
                        ticket_id=ticket_id,
                        task_id=task_id,
                        status=TaskStatus.waiting,
                        waiting_on="Cannot fix on site",
                        note=text or "Cannot fix on site",
                        cause=f"{actor_name} cannot fix it",
                    )
                ],
                now,
                actor=EventActor.field,
                actor_user_id=actor_user_id,
            )
        out.deliveries += await notify_staff(
            db,
            notifier,
            kind="field_cannot_fix",
            title=f"Cannot fix: ARB-{number}",
            body=text or f"{actor_name} cannot fix it on site",
            ticket_id=ticket_id,
            now=now,
        )
    elif kind == "fixed":
        if task_open:
            await store.apply(
                [
                    UpdateTask(
                        ticket_id=ticket_id,
                        task_id=task_id,
                        status=TaskStatus.done,
                        note=text or "Fixed on site",
                        cause=f"{actor_name} reports it fixed",
                    )
                ],
                now,
                actor=EventActor.field,
                actor_user_id=actor_user_id,
            )
        out = await propose_resolution(
            db, ticket_id, llm=llm, playbook=playbook, notifier=notifier, now=now
        )
    ticket = await db.get(Ticket, ticket_id)
    await db.flush()
    if ticket is None:
        raise TicketConflict("Ticket not found")
    return ReplyResult(status=ticket.status, ticket_number=ticket.number, outcome=out)
