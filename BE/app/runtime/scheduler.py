"""Background ticks (plan B4/B5): run the case checks, chase overdue work, prompt guest updates,
escalate unit holds and flag arrivals into held units.

`tick` is the only writer. It never commits: the caller commits, then publishes the returned
messages and tickets on the hub and delivers the notifications (same order as the guest route)."""

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db import chat_repo
from app.adapters.db.models import (
    Conversation,
    Job,
    Message,
    Reservation,
    TaskRow,
    Ticket,
    TicketEventRow,
    TicketUnit,
    Unit,
    UnitHold,
    User,
)
from app.adapters.db.ticket_store import PostgresTicketStore
from app.agent.guard import reply_problem
from app.auth.fix_links import sign_fix_link
from app.config import get_settings
from app.domain.auth import Role
from app.domain.checks import CheckContext, CleaningFacts, HoldFacts, find_issues, hold_issues
from app.domain.enums import (
    CLOSED_STATUSES,
    ConversationOwner,
    CreatedBy,
    EventActor,
    HoldStatus,
    MessageRole,
    Priority,
    TaskKind,
    TaskStatus,
    TicketEventKind,
)
from app.domain.playbook import CaseType, Playbook
from app.domain.reconcile import AddTask, Command, Flag
from app.domain.tasks import Case, TaskSpec
from app.ports.llm import LLM, LLMError
from app.ports.notifier import NotificationIn, Notifier, PendingDelivery
from app.use_cases.guest_owner import GUEST_COMMS, staff_recipients_for_ticket
from app.use_cases.unit_fix import FIX_CASE_TYPE

log = logging.getLogger(__name__)

BERLIN = ZoneInfo("Europe/Berlin")
CHASE_QUIET = timedelta(minutes=15)  # nothing fires before this long after the reference
CHASE_STEP0 = timedelta(minutes=75)  # step 0 runs until here; then one step per hour
DEFAULT_HOLD_MAX_AGE = timedelta(hours=24)
ARRIVAL_WINDOW_DAYS = 7
GUEST_QUIET = timedelta(minutes=30)
GUEST_SLOT_S = 1800
REPEAT_WINDOW = timedelta(days=60)
FIELD_TEAMS = frozenset({"maintenance", "cleaning", "field_ops"})
RELOCATION_STEPS = frozenset({"relocate_guest", "relocate_arriving_guest"})
ARRIVAL_STEP = "relocate_arriving_guest"
CENTRAL_OPS = "central_ops"
OPEN_HOLD = (HoldStatus.active, HoldStatus.release_proposed)


def chase_step(elapsed: timedelta) -> int | None:
    """None before 15 min; 0 until 75 min; then one step per 60 min (plan B4)."""
    if elapsed < CHASE_QUIET:
        return None
    if elapsed < CHASE_STEP0:
        return 0
    return 1 + (elapsed - CHASE_STEP0) // timedelta(minutes=60)


class GuestUpdate(BaseModel):
    text: str


@dataclass
class TickResult:
    ticket_ids: set[uuid.UUID] = field(default_factory=set)
    messages: list[tuple[uuid.UUID, Message]] = field(default_factory=list)
    deliveries: list[PendingDelivery] = field(default_factory=list)


class _Ledger:
    """Events already written for the open cases (plus those written earlier in this tick),
    so every chase, escalation, flag and prompt fires once."""

    def __init__(self, rows: list[TicketEventRow]) -> None:
        self.rows = rows

    def has(self, kind: TicketEventKind, ticket_id: uuid.UUID, **data: object) -> bool:
        return any(
            r.kind == kind
            and r.ticket_id == ticket_id
            and all((r.data or {}).get(k) == v for k, v in data.items())
            for r in self.rows
        )

    def add(self, ticket_id: uuid.UUID, kind: TicketEventKind, data: dict) -> None:
        self.rows.append(TicketEventRow(ticket_id=ticket_id, kind=kind, data=data))


async def _ledger(db: AsyncSession, ticket_ids: list[uuid.UUID]) -> _Ledger:
    kinds = [
        TicketEventKind.chased,
        TicketEventKind.hold_escalated,
        TicketEventKind.check_flag,
        TicketEventKind.fix_reminded,
    ]
    rows = (
        await db.execute(
            sa.select(TicketEventRow).where(
                TicketEventRow.ticket_id.in_(ticket_ids), TicketEventRow.kind.in_(kinds)
            )
        )
    ).scalars()
    return _Ledger(list(rows))


def _event(
    db: AsyncSession,
    ticket_id: uuid.UUID,
    kind: TicketEventKind,
    *,
    now: datetime,
    cause: str,
    data: dict,
    task_id: uuid.UUID | None = None,
) -> None:
    db.add(
        TicketEventRow(
            ticket_id=ticket_id,
            task_id=task_id,
            at=now,
            actor=EventActor.system,
            kind=kind,
            cause=cause,
            data=data,
        )
    )


def _to_user(
    items: list[NotificationIn],
    user: User,
    *,
    kind: str,
    title: str,
    body: str,
    ticket_id: uuid.UUID | None = None,
    conversation_id: uuid.UUID | None = None,
) -> None:
    items.append(
        NotificationIn(
            user_id=user.id,
            kind=kind,
            title=title,
            body=body,
            ticket_id=ticket_id,
            conversation_id=conversation_id,
            email=True,
            recipient_email=user.email,
        )
    )


def _hold_rule(playbook: Playbook, case_type_id: str | None):  # noqa: ANN201
    case_type: CaseType | None = next(
        (c for c in playbook.case_types if c.id == case_type_id), None
    )
    return case_type.hold if case_type else None


async def _ticket_conversation(db: AsyncSession, ticket_id: uuid.UUID) -> uuid.UUID | None:
    return (
        await db.execute(sa.select(Ticket.conversation_id).where(Ticket.id == ticket_id))
    ).scalar_one()


async def _last_outbound(db: AsyncSession, conversation_id: uuid.UUID | None) -> Message | None:
    if conversation_id is None:
        return None
    return (
        await db.execute(
            sa.select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.role.in_([MessageRole.agent, MessageRole.human]),
            )
            .order_by(Message.at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def _cleaning_facts(db: AsyncSession, case: Case) -> CleaningFacts | None:
    """The departure cleaning of the case's stay, next to its check-out (cleaning plan)."""
    if not case.reservation_ids:
        return None
    reservation = await db.get(Reservation, case.reservation_ids[0])
    if reservation is None:
        return None
    checkout = datetime.combine(reservation.check_out, time(11, 0), tzinfo=BERLIN).astimezone(UTC)
    job = (
        await db.execute(
            sa.select(Job).where(
                Job.reservation_id == reservation.id,
                Job.department == "housekeeping",
                Job.scheduled_date == reservation.check_out,
            )
        )
    ).scalar_one_or_none()
    departure = None
    if job is not None and job.scheduled_date is not None:
        clock = time.fromisoformat(job.scheduled_time) if job.scheduled_time else time(12, 0)
        departure = datetime.combine(job.scheduled_date, clock, tzinfo=BERLIN).astimezone(UTC)
    return CleaningFacts(checkout_at=checkout, departure_cleaning_at=departure)


async def _repeat_of_closed_case(db: AsyncSession, case: Case, now: datetime) -> bool:
    if not case.unit_ids or not case.case_type:
        return False
    found = await db.execute(
        sa.select(Ticket.id)
        .join(TicketUnit, TicketUnit.ticket_id == Ticket.id)
        .where(
            TicketUnit.unit_id.in_(case.unit_ids),
            Ticket.case_type == case.case_type,
            Ticket.id != case.id,
            Ticket.status.in_(CLOSED_STATUSES),
            Ticket.closed_at >= now - REPEAT_WINDOW,
        )
        .limit(1)
    )
    return found.first() is not None


async def _occupied(db: AsyncSession, unit_id: str, today: date) -> bool:
    rows = await db.execute(
        sa.select(Reservation.id).where(
            Reservation.unit_id == unit_id,
            Reservation.check_in <= today,
            Reservation.check_out > today,
            sa.or_(Reservation.status.is_(None), Reservation.status != "cancelled"),
        )
    )
    return rows.first() is not None


async def _arriving(db: AsyncSession, unit_id: str, today: date) -> bool:
    rows = await db.execute(
        sa.select(Reservation.id).where(
            Reservation.unit_id == unit_id,
            Reservation.check_in >= today,
            Reservation.check_in <= today + timedelta(days=ARRIVAL_WINDOW_DAYS),
            sa.or_(Reservation.status.is_(None), Reservation.status != "cancelled"),
        )
    )
    return rows.first() is not None


async def _check_case(
    db: AsyncSession,
    store: PostgresTicketStore,
    case: Case,
    playbook: Playbook,
    now: datetime,
    ledger: _Ledger,
    result: TickResult,
) -> None:
    """Runs find_issues and hold_issues; writes one flag per (case, code) and the arrival task."""
    conversation_id = await _ticket_conversation(db, case.id)
    last = await _last_outbound(db, conversation_id)
    holds = (
        (
            await db.execute(
                sa.select(UnitHold).where(
                    UnitHold.ticket_id == case.id, UnitHold.status.in_(OPEN_HOLD)
                )
            )
        )
        .scalars()
        .all()
    )
    today = now.astimezone(BERLIN).date()
    rule = _hold_rule(playbook, case.case_type)
    hold_facts = [
        HoldFacts(
            status=h.status,
            placed_at=h.placed_at,
            max_age_hours=rule.max_age_hours if rule else None,
            unit_occupied=await _occupied(db, h.unit_id, today),
        )
        for h in holds
    ]
    has_relocation = any(t.is_open and t.playbook_step in RELOCATION_STEPS for t in case.tasks)
    context = CheckContext(
        last_guest_facing_message=last.text if last and last.role is MessageRole.agent else None,
        cleaning=await _cleaning_facts(db, case),
        repeat_of_closed_case=await _repeat_of_closed_case(db, case, now),
    )
    issues = find_issues(case, playbook, context, now) + hold_issues(
        case, hold_facts, moved_without_hold=has_relocation and not holds, now=now
    )
    commands: list[Command] = []
    flagged = {
        r.data.get("code")
        for r in ledger.rows
        if r.kind == TicketEventKind.check_flag and r.ticket_id == case.id
    }
    for issue in issues:
        if issue.code in flagged:
            continue
        flagged.add(issue.code)
        commands.append(Flag(ticket_id=case.id, code=issue.code, message=issue.message))
        ledger.add(case.id, TicketEventKind.check_flag, {"code": issue.code})
    has_arrival_task = any(t.is_open and t.playbook_step == ARRIVAL_STEP for t in case.tasks)
    if (
        holds
        and not has_arrival_task
        and any([await _arriving(db, h.unit_id, today) for h in holds])
    ):
        commands.append(
            AddTask(
                ticket_id=case.id,
                spec=TaskSpec(
                    team=CENTRAL_OPS,
                    kind=TaskKind.info,
                    title="Move the arriving guest out of the held unit",
                    blocks_closure=False,
                    priority=Priority.high,
                    playbook_step=ARRIVAL_STEP,
                ),
                cause="arrival into a held unit",
            )
        )
        if "held_unit_has_arrivals" not in flagged:
            commands.append(
                Flag(
                    ticket_id=case.id,
                    code="held_unit_has_arrivals",
                    message="A guest arrives within 7 days into a held unit",
                )
            )
            ledger.add(case.id, TicketEventKind.check_flag, {"code": "held_unit_has_arrivals"})
    if commands:
        await store.apply(commands, now, actor=EventActor.system, created_by=CreatedBy.system)
        result.ticket_ids.add(case.id)


async def _chase(
    db: AsyncSession,
    case: Case,
    now: datetime,
    ledger: _Ledger,
    notify: list[NotificationIn],
    result: TickResult,
) -> None:
    """Chase overdue tasks (any team) and unowned field tasks (plan B4)."""
    held = set(
        (
            await db.execute(
                sa.select(UnitHold.task_id).where(
                    UnitHold.ticket_id == case.id,
                    UnitHold.status.in_(OPEN_HOLD),
                    UnitHold.task_id.is_not(None),
                )
            )
        ).scalars()
    )
    for task in case.tasks:
        if not task.is_open or task.id in held:
            continue
        due: list[tuple[str, datetime]] = []
        if task.due_at is not None and task.due_at < now:
            due.append(("task_overdue", task.due_at))
        unowned = task.assignee_user_id is None and task.assignee_ref is None
        if (
            unowned
            and task.team in FIELD_TEAMS
            and task.status is TaskStatus.todo
            and task.created_at
        ):
            due.append(("task_without_owner", task.created_at))
        for code, ref in due:
            step = chase_step(now - ref)
            if step is None or ledger.has(
                TicketEventKind.chased, case.id, task_id=str(task.id), code=code, step=step
            ):
                continue
            data = {"task_id": str(task.id), "code": code, "step": step}
            _event(
                db,
                case.id,
                TicketEventKind.chased,
                now=now,
                cause=f"{code} step {step}",
                data=data,
                task_id=task.id,
            )
            ledger.add(case.id, TicketEventKind.chased, data)
            if task.team == GUEST_COMMS:
                users = await staff_recipients_for_ticket(db, case.id, include_managers=False)
            else:
                users = list(
                    (await db.execute(sa.select(User).where(User.team == task.team))).scalars()
                )
            for user in users:
                _to_user(
                    notify,
                    user,
                    kind="chase",
                    title=f"Overdue: {task.title}",
                    body=f"{code} on case {case.number}",
                    ticket_id=case.id,
                )
            result.ticket_ids.add(case.id)


async def _guest_update(
    db: AsyncSession,
    llm: LLM,
    case: Case,
    playbook: Playbook,
    now: datetime,
    ledger: _Ledger,
    result: TickResult,
    notify: list[NotificationIn],
) -> None:
    """One status line per 30-minute slot for an urgent case whose guest waits (plan B4)."""
    if case.priority is not Priority.urgent or not case.is_open:
        return
    conversation_id = await _ticket_conversation(db, case.id)
    conversation = await db.get(Conversation, conversation_id) if conversation_id else None
    if conversation is None:
        return
    last = await _last_outbound(db, conversation.id)
    if last is not None and now - last.at.astimezone(UTC) < GUEST_QUIET:
        return
    slot = int(now.timestamp()) // GUEST_SLOT_S
    if ledger.has(TicketEventKind.chased, case.id, type="guest_update", slot=slot):
        return
    data = {"type": "guest_update", "slot": slot}
    note: str | None = None
    if conversation.owner == ConversationOwner.human:
        owner = (
            await db.get(User, conversation.owner_user_id) if conversation.owner_user_id else None
        )
        if owner is not None:
            _to_user(
                notify,
                owner,
                kind="guest_update_due",
                title=f"Guest update due on {case.number}",
                body="The guest has not heard from us for a while.",
                ticket_id=case.id,
                conversation_id=conversation.id,
            )
    else:
        note = await _post_guest_update(db, llm, case, conversation, playbook, now, result)
    _event(db, case.id, TicketEventKind.chased, now=now, cause="guest update slot", data=data)
    ledger.add(case.id, TicketEventKind.chased, data)
    if note:
        _event(db, case.id, TicketEventKind.note, now=now, cause=note, data={})
    result.ticket_ids.add(case.id)


async def _post_guest_update(
    db: AsyncSession,
    llm: LLM,
    case: Case,
    conversation: Conversation,
    playbook: Playbook,
    now: datetime,
    result: TickResult,
) -> str | None:
    """Posts the agent's status line. Returns the note to record when nothing was posted."""
    prompt = (
        "Write ONE short sentence telling the guest that their request is being worked on. "
        f"Language code: {conversation.language}. Do not name amounts, times, promises, "
        f"internal ids or teams. Request: {case.title}."
    )
    try:
        out = await llm.generate_json(
            tier="lite",
            system="You write short, calm status updates for hotel guests.",
            prompt=prompt,
            schema=GuestUpdate,
            timeout_s=8,
        )
    except LLMError:
        return "guest update skipped: model error"
    text = out.value.text.strip()
    problem = reply_problem(text, playbook) if text else "empty"
    if problem:
        return f"guest update withheld: {problem}"
    message = await chat_repo.add_message(
        db,
        conversation_id=conversation.id,
        role=MessageRole.agent,
        text=text,
        at=now,
        llm_meta={"kind": "status_update", "model": out.model},
    )
    result.messages.append((conversation.id, message))
    return None


async def _hold_trigger(
    db: AsyncSession, hold: UnitHold, playbook: Playbook, now: datetime
) -> datetime | None:
    """Escalation reference time: an overdue fix task, else the hold's age limit when no task of
    the case is in progress. None while work is under way."""
    tasks = (
        (await db.execute(sa.select(TaskRow).where(TaskRow.ticket_id == hold.ticket_id)))
        .scalars()
        .all()
    )
    overdue = [
        t.due_at
        for t in tasks
        if t.kind == TaskKind.fix
        and (hold.task_id is None or t.id == hold.task_id)  # the confirmation sets the deadline
        and t.status not in (TaskStatus.done, TaskStatus.cancelled)
        and t.due_at is not None
        and t.due_at < now
    ]
    if overdue:
        return min(overdue)
    if any(t.status == TaskStatus.in_progress for t in tasks):
        return None
    ticket = await db.get(Ticket, hold.ticket_id)
    rule = _hold_rule(playbook, ticket.case_type if ticket else None)
    max_age = (
        timedelta(hours=rule.max_age_hours) if rule and rule.max_age_hours else DEFAULT_HOLD_MAX_AGE
    )
    return hold.placed_at + max_age


async def _remind_fix(
    db: AsyncSession,
    hold: UnitHold,
    now: datetime,
    ledger: _Ledger,
    notify: list[NotificationIn],
    result: TickResult,
) -> None:
    """Step 0 for a unit fix: the assignee gets the fix email again with a fresh signed link;
    with no assignee, the property-management managers are told instead."""
    if ledger.has(TicketEventKind.fix_reminded, hold.ticket_id, hold_id=str(hold.id), step=0):
        return
    data = {"step": 0, "hold_id": str(hold.id)}
    _event(
        db,
        hold.ticket_id,
        TicketEventKind.fix_reminded,
        now=now,
        cause="Unit fix reminder",
        data=data,
    )
    ledger.add(hold.ticket_id, TicketEventKind.fix_reminded, data)
    unit = await db.get(Unit, hold.unit_id)
    unit_name = unit.name if unit is not None else hold.unit_id
    task = await db.get(TaskRow, hold.task_id) if hold.task_id is not None else None
    assignee = (
        await db.get(User, task.assignee_user_id)
        if task is not None and task.assignee_user_id is not None
        else None
    )
    title = f"Reminder: {unit_name} is still off sale"
    body = "The unit stays off sale until the fix is confirmed."
    if assignee is not None:
        base = get_settings().app_base_url.rstrip("/")
        notify.append(
            NotificationIn(
                user_id=assignee.id,
                kind="fix_reminder",
                title=title,
                body=body,
                ticket_id=hold.ticket_id,
                email=True,
                recipient_email=assignee.email,
                link=f"{base}/fix/{sign_fix_link(hold.id, assignee.id)}",
            )
        )
    else:
        managers = (
            await db.execute(
                sa.select(User).where(User.role == Role.manager, User.team == "property_management")
            )
        ).scalars()
        for user in managers:
            _to_user(
                notify,
                user,
                kind="fix_reminder",
                title=title,
                body=body,
                ticket_id=hold.ticket_id,
            )
    result.ticket_ids.add(hold.ticket_id)


async def _escalate_holds(
    db: AsyncSession,
    playbook: Playbook,
    now: datetime,
    ledger: _Ledger,
    notify: list[NotificationIn],
    result: TickResult,
) -> None:
    """Step 0 tells the property-management team (a unit fix's assignee gets a reminder);
    step 1 and later tell every manager."""
    holds = (
        (await db.execute(sa.select(UnitHold).where(UnitHold.status.in_(OPEN_HOLD))))
        .scalars()
        .all()
    )
    for hold in holds:
        trigger = await _hold_trigger(db, hold, playbook, now)
        if trigger is None:
            continue
        step = chase_step(now - trigger)
        if step is None:
            continue
        ticket = await db.get(Ticket, hold.ticket_id)
        if step == 0 and ticket is not None and ticket.case_type == FIX_CASE_TYPE:
            await _remind_fix(db, hold, now, ledger, notify, result)
            continue
        if ledger.has(
            TicketEventKind.hold_escalated, hold.ticket_id, hold_id=str(hold.id), step=step
        ):
            continue
        data = {"step": step, "hold_id": str(hold.id)}
        _event(
            db,
            hold.ticket_id,
            TicketEventKind.hold_escalated,
            now=now,
            cause=f"hold escalation step {step}",
            data=data,
        )
        ledger.add(hold.ticket_id, TicketEventKind.hold_escalated, data)
        if step == 0:
            query = sa.select(User).where(
                User.role == Role.manager, User.team == "property_management"
            )
        else:
            query = sa.select(User).where(User.role == Role.manager)
        for user in (await db.execute(query)).scalars():
            _to_user(
                notify,
                user,
                kind="hold_escalated",
                title="Unit hold needs attention",
                body=f"A unit hold has been open for a while (step {step}).",
                ticket_id=hold.ticket_id,
            )
        result.ticket_ids.add(hold.ticket_id)


async def tick(
    db: AsyncSession,
    *,
    playbook: Playbook,
    llm: LLM,
    notifier: Notifier,
    now: datetime,
) -> TickResult:
    """One pass over the open cases and the unit holds. The caller commits."""
    store = PostgresTicketStore(db)
    cases = await store.all_open_cases()
    ledger = await _ledger(db, [c.id for c in cases])
    result = TickResult()
    notify: list[NotificationIn] = []
    for case in cases:
        await _check_case(db, store, case, playbook, now, ledger, result)
        await _chase(db, case, now, ledger, notify, result)
        await _guest_update(db, llm, case, playbook, now, ledger, result, notify)
    await _escalate_holds(db, playbook, now, ledger, notify, result)
    if notify:
        result.deliveries = await notifier.record(db, notify, now=now)
    return result


async def run_scheduler(app, *, interval_s: int) -> None:  # type: ignore[no-untyped-def]
    """The single background worker: one tick every `interval_s` seconds until cancelled.
    Commits, then publishes on the hub and delivers notifications."""
    from app.db import SessionLocal

    while True:
        await asyncio.sleep(interval_s)
        try:
            async with SessionLocal() as db:
                result = await tick(
                    db,
                    playbook=app.state.playbook.get(),
                    llm=app.state.llm,
                    notifier=app.state.notifier,
                    now=app.state.clock.now(),
                )
                await db.commit()
        except Exception:
            log.exception("scheduler tick failed")
            continue
        publish_result(app.state.hub, result)
        if result.deliveries:
            await app.state.notifier.deliver(result.deliveries)


def publish_result(hub, result: TickResult) -> None:
    """Hub events after commit: the board tickets and the posted guest messages."""
    for ticket_id in result.ticket_ids:
        hub.publish("board", {"type": "ticket", "ticket_id": str(ticket_id)})
    for conversation_id, message in result.messages:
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
