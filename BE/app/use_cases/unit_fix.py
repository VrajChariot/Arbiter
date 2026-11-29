"""Unit fix tickets: a blocked unit waits for a property manager to confirm the fix.

The guest ticket keeps its own rules. The fix is a linked child ticket (`unit_fix`, internal,
team property_management) that owns the unit hold, the PM email and the confirmation.
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import Person, TaskRow, Ticket, TicketUnit, Unit, UnitHold, User
from app.adapters.db.ticket_store import PostgresTicketStore
from app.adapters.db.unit_availability import PostgresUnitAvailability
from app.auth.fix_links import sign_fix_link
from app.config import get_settings
from app.domain.auth import Role
from app.domain.enums import (
    CLOSED_STATUSES,
    CreatedBy,
    EventActor,
    HoldKind,
    HoldPlacer,
    HoldStatus,
    Scope,
    TaskKind,
    TaskStatus,
    TicketEventKind,
    TicketStatus,
)
from app.domain.playbook import Playbook
from app.domain.reconcile import CreateCase, Flag, LinkCase, SetFacts, UpdateTask
from app.domain.tasks import Case, TaskSpec, fix_tasks, is_unit_defect
from app.ports.notifier import NotificationIn
from app.use_cases.guest_owner import staff_recipients_for_ticket
from app.use_cases.resolution import add_event, set_ticket_status

log = logging.getLogger(__name__)

FIX_CASE_TYPE = "unit_fix"
FIX_TEAM = "property_management"
DEFAULT_FIX_HOURS = 24
GUEST_TZ = ZoneInfo("Europe/Berlin")


class FixAlreadyConfirmed(Exception):
    """The hold of this fix is already released."""


@dataclass
class UnitFixOutcome:
    fix_ticket_id: uuid.UUID
    hold_id: uuid.UUID
    created: bool
    notifications: list[NotificationIn] = field(default_factory=list)
    flags: list[Flag] = field(default_factory=list)


async def property_manager_for_unit(db: AsyncSession, unit_id: str) -> User | None:
    """The property manager of the unit's city, or the first property-management manager."""
    unit = await db.get(Unit, unit_id)
    if unit is not None and unit.city:
        people = (
            await db.execute(
                sa.select(Person)
                .where(
                    Person.kind == "Employee",
                    Person.status == "active",
                    Person.description.startswith("Property Manager"),
                    Person.city == unit.city,
                )
                .order_by(Person.name)
            )
        ).scalars()
        for person in people:
            user = await _user_for_person(db, person)
            if user is not None:
                return user
    fallback = (
        await db.execute(
            sa.select(User)
            .where(User.role == Role.manager, User.team == FIX_TEAM)
            .order_by(User.name)
            .limit(1)
        )
    ).scalar_one_or_none()
    if fallback is not None:
        log.warning("No property manager for unit %s; using %s", unit_id, fallback.name)
    return fallback


async def _user_for_person(db: AsyncSession, person: Person) -> User | None:
    if person.email:
        user = (
            await db.execute(
                sa.select(User).where(sa.func.lower(User.email) == person.email.lower())
            )
        ).scalar_one_or_none()
        if user is not None:
            return user
    return (await db.execute(sa.select(User).where(User.name == person.name))).scalar_one_or_none()


@dataclass
class ApartmentTicket:
    ticket_id: uuid.UUID
    created: bool
    pm: User | None


async def _existing_fix(
    db: AsyncSession, source: Case, unit_id: str
) -> tuple[uuid.UUID, bool] | None:
    """The apartment ticket for this problem in this flat: the one already opened for this guest
    ticket, else an open one another report of the same problem opened. Returns its id and
    whether it belongs to this guest ticket."""
    rows = (
        await db.execute(
            sa.select(Ticket)
            .join(TicketUnit, TicketUnit.ticket_id == Ticket.id)
            .where(
                Ticket.case_type == FIX_CASE_TYPE,
                Ticket.status.notin_(list(CLOSED_STATUSES)),
                TicketUnit.unit_id == unit_id,
            )
            .order_by(Ticket.number)
        )
    ).scalars()
    same_problem = None
    for ticket in rows:
        if ticket.parent_id == source.id:
            return ticket.id, True
        if (
            same_problem is None
            and (ticket.state or {}).get("source_case_type") == source.case_type
        ):
            same_problem = ticket.id
    return (same_problem, False) if same_problem is not None else None


def _actor(placed_by: HoldPlacer) -> EventActor:
    return {HoldPlacer.agent: EventActor.agent, HoldPlacer.human: EventActor.human}.get(
        placed_by, EventActor.system
    )


async def ensure_apartment_ticket(
    db: AsyncSession,
    *,
    source: Case,
    unit_id: str,
    playbook: Playbook,
    now: datetime,
    placed_by: HoldPlacer,
    placed_by_user_id: uuid.UUID | None = None,
) -> ApartmentTicket:
    """The apartment ticket for a guest ticket's problem: the on-site work and the property
    manager's confirmation. The guest ticket keeps only the guest's side. Blocking the unit is a
    separate step (`block_unit`)."""
    pm = await property_manager_for_unit(db, unit_id)
    existing = await _existing_fix(db, source, unit_id)
    if existing is not None:
        existing_id, own = existing
        if not own:
            # Same problem in the same flat from another report: one apartment ticket, one hold,
            # one email. Both tickets say so.
            note = f"Also reported on guest ticket ARB-{source.number}"
            add_event(
                db, existing_id, TicketEventKind.linked, note, now=now, actor=_actor(placed_by)
            )
            add_event(
                db,
                source.id,
                TicketEventKind.linked,
                f"The unit fix for this flat is already open (ticket {existing_id})",
                now=now,
                actor=_actor(placed_by),
            )
        return ApartmentTicket(existing_id, False, pm)

    unit = await db.get(Unit, unit_id)
    unit_name = unit.name if unit is not None else unit_id
    source_type = playbook.case(source.case_type) if source.case_type else None
    hours = (source_type.hold.max_age_hours if source_type else None) or DEFAULT_FIX_HOURS
    actor = _actor(placed_by)
    store = PostgresTicketStore(db)

    created = await store.apply(
        [
            CreateCase(
                case_type_id=FIX_CASE_TYPE,
                title=f"Unit fix: {unit_name}",
                summary=source.problem or source.title,
                scope=Scope.unit,
                team=FIX_TEAM,
                priority=source.priority,
                tasks=[
                    TaskSpec(
                        team=FIX_TEAM,
                        kind=TaskKind.fix,
                        title="Confirm the unit is fixed",
                        blocks_closure=True,
                        priority=source.priority,
                        due_at=now + timedelta(hours=hours),
                    ),
                    *(
                        fix_tasks(source_type, source.priority, now, playbook.response_minutes)
                        if source_type is not None and is_unit_defect(source_type)
                        else []
                    ),
                ],
                unit_ids=[unit_id],
                cause=f"Unit fix for ARB-{source.number}",
            )
        ],
        now,
        actor=actor,
        actor_user_id=placed_by_user_id,
        created_by=CreatedBy.system,
    )
    fix_id = created.created[0]
    source_ticket = await db.get(Ticket, source.id)
    fix_ticket = await db.get(Ticket, fix_id)
    if source_ticket is not None and fix_ticket is not None:
        # The guest's contact also follows the unit fix, and may confirm it.
        fix_ticket.guest_owner_user_id = source_ticket.guest_owner_user_id
        fix_ticket.state = {**(fix_ticket.state or {}), "source_case_type": source.case_type}
    await store.apply(
        [LinkCase(parent=source.id, child_ticket_id=fix_id)],
        now,
        actor=actor,
        actor_user_id=placed_by_user_id,
        created_by=CreatedBy.system,
    )
    fix_case = await store.get_case(fix_id)
    assert fix_case is not None and fix_case.tasks
    if pm is not None:
        await store.apply(
            [
                UpdateTask(
                    ticket_id=fix_id,
                    task_id=fix_case.tasks[0].id,
                    assignee_user_id=pm.id,
                    cause=f"Assigned to {pm.name}: property manager for {unit_name}",
                )
            ],
            now,
            actor=actor,
            actor_user_id=placed_by_user_id,
            created_by=CreatedBy.system,
        )
    return ApartmentTicket(fix_id, True, pm)


async def block_unit(
    db: AsyncSession,
    *,
    fix_id: uuid.UUID,
    source_number: int | None,
    problem: str,
    reason: str,
    unit_id: str,
    kind: HoldKind,
    placed_by: HoldPlacer,
    now: datetime,
    pm: User | None,
    hours: int = DEFAULT_FIX_HOURS,
    placed_by_user_id: uuid.UUID | None = None,
) -> UnitFixOutcome:
    """Take the unit off sale for the apartment ticket and email the property manager the link."""
    unit = await db.get(Unit, unit_id)
    unit_name = unit.name if unit is not None else unit_id
    actor = _actor(placed_by)
    hold = await PostgresUnitAvailability(db).place_hold(
        unit_id=unit_id,
        ticket_id=fix_id,
        kind=kind,
        reason=reason,
        placed_by=placed_by,
        now=now,
    )
    if hold.task_id is not None:
        # The deadline (and so the reminders) counts from the block, not from the ticket opening.
        task = await db.get(TaskRow, hold.task_id)
        if task is not None:
            task.due_at = now + timedelta(hours=hours)
    local_time = now.astimezone(GUEST_TZ).strftime("%H:%M")
    add_event(
        db,
        fix_id,
        TicketEventKind.fix_requested,
        "Fix requested"
        + (f" from ARB-{source_number}" if source_number is not None else "")
        + (f": {pm.name}" if pm is not None else ": no property manager found"),
        now=now,
        actor=actor,
        user_id=placed_by_user_id,
        data={
            "hold_id": str(hold.id),
            "guest_ticket": source_number,
            "pm_user_id": str(pm.id) if pm else None,
        },
    )
    if pm is None:
        return UnitFixOutcome(
            fix_ticket_id=fix_id,
            hold_id=hold.id,
            created=True,
            flags=[
                Flag(
                    ticket_id=fix_id,
                    code="fix_request_unsent",
                    message="No property manager found for this unit",
                )
            ],
        )

    base = get_settings().app_base_url.rstrip("/")
    link = f"{base}/fix/{sign_fix_link(hold.id, pm.id)}"
    reported = (
        f"Reported on guest ticket ARB-{source_number} at {local_time}.\n" if source_number else ""
    )
    notification = NotificationIn(
        user_id=pm.id,
        kind="fix_request",
        title=f"Fix needed: {unit_name} is off sale until you confirm",
        body=(
            f"{problem}\n{reported}{unit_name} is not offered for rent until you confirm the fix."
        ),
        link=link,
        ticket_id=fix_id,
        email=True,
        recipient_email=pm.email,
    )
    pm_task = (
        await db.execute(
            sa.select(TaskRow.id)
            .where(
                TaskRow.ticket_id == fix_id,
                TaskRow.team == "property_management",
                TaskRow.status == TaskStatus.todo,
            )
            .order_by(TaskRow.seq)
            .limit(1)
        )
    ).scalar_one_or_none()
    if pm_task is not None:
        await PostgresTicketStore(db).apply(
            [
                UpdateTask(
                    ticket_id=fix_id,
                    task_id=pm_task,
                    status=TaskStatus.waiting,
                    waiting_on=f"Reply from {pm.name}",
                    cause=f"Fix request mailed to {pm.name}",
                )
            ],
            now,
            actor=EventActor.system,
        )
    return UnitFixOutcome(
        fix_ticket_id=fix_id,
        hold_id=hold.id,
        created=True,
        notifications=[notification],
    )


async def open_unit_fix(
    db: AsyncSession,
    *,
    source: Case,
    unit_id: str,
    kind: HoldKind,
    placed_by: HoldPlacer,
    playbook: Playbook,
    now: datetime,
    placed_by_user_id: uuid.UUID | None = None,
) -> UnitFixOutcome:
    """Open (or find) the apartment ticket for `source`, hold the unit and email the PM.
    `created` is False when the unit is already blocked for this case."""
    apartment = await ensure_apartment_ticket(
        db,
        source=source,
        unit_id=unit_id,
        playbook=playbook,
        now=now,
        placed_by=placed_by,
        placed_by_user_id=placed_by_user_id,
    )
    source_type = playbook.case(source.case_type) if source.case_type else None
    hours = (source_type.hold.max_age_hours if source_type else None) or DEFAULT_FIX_HOURS
    active = await db.scalar(
        sa.select(UnitHold.id).where(
            UnitHold.ticket_id == apartment.ticket_id, UnitHold.status != HoldStatus.released
        )
    )
    if active is not None:
        return UnitFixOutcome(fix_ticket_id=apartment.ticket_id, hold_id=active, created=False)
    return await block_unit(
        db,
        fix_id=apartment.ticket_id,
        source_number=source.number,
        problem=source.problem or source.title,
        reason=source.title,
        unit_id=unit_id,
        kind=kind,
        placed_by=placed_by,
        now=now,
        pm=apartment.pm,
        hours=hours,
        placed_by_user_id=placed_by_user_id,
    )


async def _hold_row(db: AsyncSession, hold_id: uuid.UUID) -> UnitHold:
    row = await db.get(UnitHold, hold_id)
    if row is None:
        raise LookupError("hold not found")
    if row.status == HoldStatus.released:
        raise FixAlreadyConfirmed
    return row


async def confirm_unit_fix(
    db: AsyncSession, *, hold_id: uuid.UUID, user_id: uuid.UUID, note: str, now: datetime
) -> list[NotificationIn]:
    """The PM confirms the fix: release the unit, resolve the fix ticket, tell the guest owner."""
    row = await _hold_row(db, hold_id)
    user = await db.get(User, user_id)
    name = user.name if user is not None else "the property manager"
    fix_id = row.ticket_id
    store = PostgresTicketStore(db)
    commands: list = [
        SetFacts(
            ticket_id=fix_id,
            fix_confirmed=True,
            guest_informed=True,
            cause="Unit fix ticket has no guest",
        )
    ]
    if row.task_id is not None:
        commands.insert(
            0,
            UpdateTask(
                ticket_id=fix_id,
                task_id=row.task_id,
                status=TaskStatus.done,
                note=note,
                cause=f"Fix confirmed by {name}",
            ),
        )
    await store.apply(
        commands,
        now,
        actor=EventActor.human,
        actor_user_id=user_id,
        created_by=CreatedBy.manager_event,
    )
    await PostgresUnitAvailability(db).release(hold_id, user_id=user_id, note=note, now=now)
    await set_ticket_status(
        db,
        fix_id,
        status=TicketStatus.resolved,
        note=f"Fixed, confirmed by {name}: {note}",
        now=now,
        actor=EventActor.human,
        user_id=user_id,
    )

    fix = await db.get(Ticket, fix_id)
    if fix is None or fix.parent_id is None:
        return []
    unit = await db.get(Unit, row.unit_id)
    unit_name = unit.name if unit is not None else row.unit_id
    return [
        NotificationIn(
            user_id=recipient.id,
            kind="unit_fixed",
            title=f"Unit fixed: {unit_name}",
            body=f"Confirmed by {name}: {note}",
            link=f"/tickets/{fix.parent_id}",
            ticket_id=fix.parent_id,
        )
        for recipient in await staff_recipients_for_ticket(
            db, fix.parent_id, include_managers=False
        )
    ]


async def note_fix_pending(
    db: AsyncSession, *, hold_id: uuid.UUID, user_id: uuid.UUID, note: str, now: datetime
) -> None:
    """The PM says the fix is not done yet: keep the hold and record the note."""
    row = await _hold_row(db, hold_id)
    if row.task_id is None:
        return
    user = await db.get(User, user_id)
    name = user.name if user is not None else "the property manager"
    await PostgresTicketStore(db).apply(
        [
            UpdateTask(
                ticket_id=row.ticket_id,
                task_id=row.task_id,
                note=note,
                cause=f"{name}: not fixed yet",
            )
        ],
        now,
        actor=EventActor.human,
        actor_user_id=user_id,
        created_by=CreatedBy.manager_event,
    )
