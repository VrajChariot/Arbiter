"""Plan Verification (Slice 6): an auto hold opens a child unit fix ticket that holds the unit,
emails the property manager, stays blocked until confirmed, and is reminded once when overdue.
"""

import uuid
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy import select

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.arbio_people import staff_from_people
from app.adapters.db.models import (
    Reservation,
    TaskRow,
    Ticket,
    TicketEventRow,
    UnitHold,
    User,
)
from app.adapters.db.ticket_store import PostgresTicketStore
from app.auth.passwords import hash_password
from app.cli import apply_staff
from app.domain.enums import (
    CLOSED_STATUSES,
    CreatedBy,
    EventActor,
    HoldKind,
    HoldPlacer,
    HoldStatus,
    Priority,
    Scope,
    TaskKind,
    TicketEventKind,
    TicketStatus,
)
from app.domain.reconcile import CreateCase
from app.runtime.scheduler import tick
from app.use_cases.handle_guest_message import handle_guest_message
from app.use_cases.unit_fix import confirm_unit_fix, open_unit_fix
from tests.fakes import FakeLLM, RecordingNotifier
from tests.use_cases.test_handle_guest_message import decision
from tests.use_cases.test_hold_story import ShowerLLM

DATA_DIR = "data/arbio"
PASS = "fix-test-password"
RSV = "rsv-3eeb36b503f1"
CASE_TYPE = "no_heating_hot_water"
PM_EMAIL = "jonas.albrecht@arbio.example"  # simulated: gets the mail, has no login
MANAGER_EMAIL = "priya.menon@arbio.example"
NOW = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)


async def _setup(db) -> tuple[str, uuid.UUID]:
    """Import seed data, staff it, create an auto-hold source case. Returns (unit_id, case_id)."""
    arbio = load_arbio(DATA_DIR)
    await import_arbio(db, arbio)
    await apply_staff(db, staff_from_people(arbio.people), hash_password(PASS))
    await db.commit()
    unit_id = (
        await db.execute(sa.select(Reservation.unit_id).where(Reservation.id == RSV))
    ).scalar_one()
    result = await PostgresTicketStore(db).apply(
        [
            CreateCase(
                case_type_id=CASE_TYPE,
                title="No hot water",
                summary="The boiler shows F.28.",
                scope=Scope.unit,
                team="maintenance",
                priority=Priority.high,
                tasks=[],
                unit_ids=[unit_id],
                cause="Test source case",
            )
        ],
        NOW,
        actor=EventActor.agent,
        created_by=CreatedBy.agent,
    )
    await db.commit()
    return unit_id, result.created[0]


async def _open_fix(db, playbook, unit_id: str, source_id: uuid.UUID):
    case = await PostgresTicketStore(db).get_case(source_id)
    assert case is not None
    outcome = await open_unit_fix(
        db,
        source=case,
        unit_id=unit_id,
        kind=HoldKind.defect,
        placed_by=HoldPlacer.agent,
        playbook=playbook,
        now=NOW,
    )
    await db.commit()
    return outcome


async def test_auto_hold_opens_fix_ticket_and_emails_pm(db, playbook):
    unit_id, source_id = await _setup(db)
    outcome = await _open_fix(db, playbook, unit_id, source_id)

    assert outcome.created
    fix = await db.get(Ticket, outcome.fix_ticket_id)
    assert fix is not None
    assert fix.case_type == "unit_fix"
    assert fix.parent_id == source_id

    hold = await db.get(UnitHold, outcome.hold_id)
    assert hold is not None
    assert hold.status == HoldStatus.active
    assert hold.unit_id == unit_id
    assert hold.ticket_id == fix.id

    fix_mail = [n for n in outcome.notifications if n.kind == "fix_request"]
    assert len(fix_mail) == 1
    assert fix_mail[0].email is True
    assert fix_mail[0].recipient_email == PM_EMAIL
    assert fix_mail[0].link is not None and "/fix/" in fix_mail[0].link


async def test_open_unit_fix_is_idempotent(db, playbook):
    unit_id, source_id = await _setup(db)
    first = await _open_fix(db, playbook, unit_id, source_id)
    second = await _open_fix(db, playbook, unit_id, source_id)
    assert second.fix_ticket_id == first.fix_ticket_id
    assert second.created is False
    assert second.notifications == []


async def test_confirm_releases_unit_and_resolves_fix_only(db, playbook):
    unit_id, source_id = await _setup(db)
    outcome = await _open_fix(db, playbook, unit_id, source_id)
    pm = (await db.execute(select(User).where(User.email == PM_EMAIL))).scalar_one()

    await confirm_unit_fix(
        db,
        hold_id=outcome.hold_id,
        user_id=pm.id,
        note="Replaced the boiler valve",
        now=NOW + timedelta(hours=2),
    )
    await db.commit()

    hold = await db.get(UnitHold, outcome.hold_id)
    assert hold is not None
    assert hold.status == HoldStatus.released
    fix = await db.get(Ticket, outcome.fix_ticket_id)
    assert fix is not None
    assert fix.status == TicketStatus.resolved
    parent = await db.get(Ticket, source_id)
    assert parent is not None
    assert parent.status not in CLOSED_STATUSES


async def test_reminder_fires_once_when_fix_is_overdue(db, playbook):
    unit_id, source_id = await _setup(db)
    outcome = await _open_fix(db, playbook, unit_id, source_id)
    notifier = RecordingNotifier()
    tick_time = NOW + timedelta(hours=24, minutes=16)

    await tick(db, playbook=playbook, llm=ShowerLLM(), notifier=notifier, now=tick_time)
    await db.commit()
    await tick(db, playbook=playbook, llm=ShowerLLM(), notifier=notifier, now=tick_time)
    await db.commit()

    events = (
        (
            await db.execute(
                select(TicketEventRow).where(
                    TicketEventRow.ticket_id == outcome.fix_ticket_id,
                    TicketEventRow.kind == TicketEventKind.fix_reminded,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(events) == 1

    reminders = [d for d in notifier.recorded if d.kind == "fix_reminder"]
    assert len(reminders) == 1
    assert reminders[0].email is True
    assert reminders[0].recipient_email == PM_EMAIL
    assert reminders[0].link is not None and "/fix/" in reminders[0].link


async def test_guest_turn_on_auto_hold_case_emails_pm_and_blocks_the_unit(
    client, db, playbook, now
):
    arbio = load_arbio(DATA_DIR)
    await import_arbio(db, arbio)
    await apply_staff(db, staff_from_people(arbio.people), hash_password(PASS))
    await db.commit()
    unit_id = (
        await db.execute(sa.select(Reservation.unit_id).where(Reservation.id == RSV))
    ).scalar_one()

    notifier = RecordingNotifier()
    llm = FakeLLM(
        [
            decision(
                "new_issue",
                CASE_TYPE,
                summary="No hot water",
                what="Hot water is off.",
                why="Guest cannot shower.",
            )
        ]
    )
    result = await handle_guest_message(
        db,
        llm=llm,
        playbook=playbook,
        reservation_id=RSV,
        text="No hot water, the boiler shows F.28",
        now=now,
        notifier=notifier,
    )
    assert result.ticket_id is not None

    fix_mail = [d for d in notifier.recorded if d.kind == "fix_request"]
    assert len(fix_mail) == 1
    assert fix_mail[0].email is True
    assert fix_mail[0].recipient_email == PM_EMAIL

    fix = (await db.execute(select(Ticket).where(Ticket.case_type == "unit_fix"))).scalar_one()
    assert fix.parent_id == result.ticket_id
    hold = (await db.execute(select(UnitHold).where(UnitHold.ticket_id == fix.id))).scalar_one()
    assert hold.status == HoldStatus.active
    assert hold.unit_id == unit_id

    login = await client.post("/api/auth/login", json={"email": MANAGER_EMAIL, "password": PASS})
    assert login.status_code == 200
    avail = await client.get(
        f"/api/units/{unit_id}/availability",
        params={"from": now.date().isoformat(), "to": (now + timedelta(days=3)).date().isoformat()},
    )
    assert avail.status_code == 200, avail.text
    assert avail.json()["offerable"] is False

    # The guest ticket is only about the guest: the on-site work lives on the unit fix ticket.
    guest_ticket = await db.get(Ticket, result.ticket_id)
    assert guest_ticket is not None and guest_ticket.team == "guest_comms"
    guest_tasks = (
        (await db.execute(select(TaskRow).where(TaskRow.ticket_id == guest_ticket.id)))
        .scalars()
        .all()
    )
    assert {t.kind for t in guest_tasks if t.blocks_closure} == {TaskKind.guest_contact}
    assert not any(t.kind is TaskKind.fix for t in guest_tasks)
    fix_tasks = (
        (await db.execute(select(TaskRow).where(TaskRow.ticket_id == fix.id))).scalars().all()
    )
    assert {t.team for t in fix_tasks} == {"property_management", "maintenance"}
    # The guest's support contact follows the fix and does not count it as their own load.
    assert fix.guest_owner_user_id == guest_ticket.guest_owner_user_id is not None


async def test_a_blocked_unit_gets_the_guest_another_unit_at_once(client, db, playbook, now):
    arbio = load_arbio(DATA_DIR)
    await import_arbio(db, arbio)
    await apply_staff(db, staff_from_people(arbio.people), hash_password(PASS))
    await db.commit()
    llm = FakeLLM([decision("new_issue", CASE_TYPE, summary="No hot water")])  # no relocation flag
    result = await handle_guest_message(
        db,
        llm=llm,
        playbook=playbook,
        reservation_id="rsv-0a334b7e3d49",  # free replacements, arrival more than 48 h away
        text="No hot water",
        now=now,
        notifier=RecordingNotifier(),
    )
    guest_ticket = await db.get(Ticket, result.ticket_id)
    assert (guest_ticket.state or {}).get("relocation", {}).get("status") == "offered"
    assert result.reply is not None and result.reply.text != "We are on it."

    # Only the replacement flat is held for the guest ticket; the defective flat is held by the
    # unit fix ticket, so the guest ticket does not wait for the repair.
    holds = (
        (await db.execute(select(UnitHold).where(UnitHold.ticket_id == guest_ticket.id)))
        .scalars()
        .all()
    )
    assert [h.kind for h in holds] == [HoldKind.closure]


async def test_the_guests_support_contact_can_confirm_the_fix(client, db, playbook, now):
    arbio = load_arbio(DATA_DIR)
    await import_arbio(db, arbio)
    await apply_staff(db, staff_from_people(arbio.people), hash_password(PASS))
    await db.commit()
    llm = FakeLLM([decision("new_issue", CASE_TYPE, summary="No hot water")])
    result = await handle_guest_message(
        db,
        llm=llm,
        playbook=playbook,
        reservation_id=RSV,
        text="No hot water",
        now=now,
        notifier=RecordingNotifier(),
    )
    guest_ticket = await db.get(Ticket, result.ticket_id)
    contact = await db.get(User, guest_ticket.guest_owner_user_id)
    fix = (await db.execute(select(Ticket).where(Ticket.case_type == "unit_fix"))).scalar_one()
    hold = (await db.execute(select(UnitHold).where(UnitHold.ticket_id == fix.id))).scalar_one()

    login = await client.post("/api/auth/login", json={"email": contact.email, "password": PASS})
    assert login.status_code == 200
    done = await client.post(f"/api/unit-holds/{hold.id}/release", json={"note": "Boiler repaired"})
    assert done.status_code == 200, done.text
    await db.refresh(fix)
    await db.refresh(guest_ticket)
    assert fix.status is TicketStatus.resolved
    assert guest_ticket.status is not TicketStatus.resolved  # the guest ticket closes on its own


async def test_two_reports_of_one_broken_boiler_share_one_apartment_ticket(db, playbook):
    unit_id, first_id = await _setup(db)
    second = (
        await PostgresTicketStore(db).apply(
            [
                CreateCase(
                    case_type_id=CASE_TYPE,
                    title="No hot water",
                    summary="Another guest, same boiler.",
                    scope=Scope.unit,
                    team="guest_comms",
                    priority=Priority.high,
                    tasks=[],
                    unit_ids=[unit_id],
                    cause="Second guest ticket",
                )
            ],
            NOW,
            actor=EventActor.agent,
            created_by=CreatedBy.agent,
        )
    ).created[0]
    await db.commit()

    first_fix = await _open_fix(db, playbook, unit_id, first_id)
    second_case = await PostgresTicketStore(db).get_case(second)
    assert second_case is not None
    again = await open_unit_fix(
        db,
        source=second_case,
        unit_id=unit_id,
        kind=HoldKind.defect,
        placed_by=HoldPlacer.agent,
        playbook=playbook,
        now=NOW,
    )

    assert again.fix_ticket_id == first_fix.fix_ticket_id
    assert again.created is False and again.notifications == []  # one hold, one email
    fixes = (await db.execute(select(Ticket).where(Ticket.case_type == "unit_fix"))).scalars().all()
    assert len(fixes) == 1
    linked = (
        (
            await db.execute(
                select(TicketEventRow).where(
                    TicketEventRow.ticket_id == first_fix.fix_ticket_id,
                    TicketEventRow.kind == TicketEventKind.linked,
                    TicketEventRow.cause.contains(f"ARB-{second_case.number}"),
                )
            )
        )
        .scalars()
        .all()
    )
    assert linked
