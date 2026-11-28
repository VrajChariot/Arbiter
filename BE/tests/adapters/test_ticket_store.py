import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db.models import TaskRow, Ticket, TicketEventRow
from app.adapters.db.ticket_store import PostgresTicketStore
from app.domain.enums import (
    Priority,
    Scope,
    TaskKind,
    TaskStatus,
    TicketEventKind,
    TicketStatus,
)
from app.domain.events import Analysis, EventKind, NormalizedEvent, PriorityOverride
from app.domain.reconcile import (
    CreateCase,
    LinkCase,
    ProposeClose,
    SetFacts,
    UpdateTask,
    reconcile,
)
from app.domain.sla import due_at
from app.domain.tasks import TaskSpec, closure_blockers

RSV, UNIT = "rsv-3eeb36b503f1", "unt-a80ad179fd0b"  # Anna Zielińska, Lindenhof Loft 31 (S01)


@pytest.fixture
async def store(db):
    await import_arbio(db, load_arbio("data/arbio"))
    await db.commit()
    return PostgresTicketStore(db)


def guest(at, text, **kw):
    return NormalizedEvent(
        at=at, kind=EventKind.guest_message, source="guest", text=text,
        reservation_id=RSV, unit_id=UNIT, **kw,
    )  # fmt: skip


async def run(store, playbook, event, analysis, now):
    """ID routing, reconcile, apply: what ingestion will do."""
    candidates = await store.open_cases(event.reservation_id, event.unit_id)
    commands = reconcile(event, analysis, candidates, playbook, now)
    return await store.apply(commands, now)


async def count(db, model):
    return (await db.execute(select(func.count()).select_from(model))).scalar_one()


async def kinds(db, ticket_id):
    rows = await db.execute(
        select(TicketEventRow.kind)
        .where(TicketEventRow.ticket_id == ticket_id)
        .order_by(TicketEventRow.at)
    )
    return [k for (k,) in rows]


async def test_second_message_about_the_same_problem_updates_the_case(db, store, playbook, now):
    a = Analysis(category="new_issue", case_type_id="no_heating_hot_water", summary="Boiler F.28")
    first = await run(store, playbook, guest(now, "Heating stopped"), a, now)
    later = now + timedelta(hours=1)
    again = Analysis(
        category="new_issue", case_type_id="no_heating_hot_water", summary="still cold"
    )
    second = await run(store, playbook, guest(later, "still cold, son is ill"), again, later)

    assert len(first.created) == 1 and second.created == []
    assert await count(db, Ticket) == 1
    case = await store.get_case(first.created[0])
    assert case is not None and case.number == 1
    assert case.reservation_ids == [RSV] and case.unit_ids == [UNIT]
    assert {(t.team, t.kind) for t in case.tasks} >= {
        ("property_management", TaskKind.approval),
        ("maintenance", TaskKind.fix),
        ("guest_comms", TaskKind.guest_contact),
    }
    assert await kinds(db, case.id) == [TicketEventKind.created, TicketEventKind.updated]


async def test_a_different_problem_is_a_second_case_with_the_next_number(db, store, playbook, now):
    await run(
        store,
        playbook,
        guest(now, "no heat"),
        Analysis(category="new_issue", case_type_id="no_heating_hot_water"),
        now,
    )
    await run(
        store,
        playbook,
        guest(now, "key box stuck"),
        Analysis(category="new_issue", case_type_id="lockout_access"),
        now,
    )
    numbers = [c.number for c in await store.open_cases(RSV, UNIT)]
    assert numbers == [1, 2]


async def test_open_cases_routes_by_reservation_or_unit_and_hides_closed(db, store, playbook, now):
    a = Analysis(category="question", case_type_id="house_info", summary="Sent wifi")
    result = await run(store, playbook, guest(now, "wifi?"), a, now)  # resolved by agent
    assert await store.open_cases(RSV, UNIT) == []
    case = await store.get_case(result.created[0])
    assert case is not None and case.status is TicketStatus.resolved_by_agent
    assert await store.open_cases() == []


async def test_status_follows_the_open_tasks(db, store, playbook, now):
    created = await run(
        store,
        playbook,
        guest(now, "no heat"),
        Analysis(category="new_issue", case_type_id="no_heating_hot_water"),
        now,
    )
    case = await store.get_case(created.created[0])
    fix = next(t for t in case.tasks if t.kind is TaskKind.fix)
    await store.apply(
        [
            UpdateTask(
                ticket_id=case.id,
                task_id=fix.id,
                status=TaskStatus.in_progress,
                cause="Technician on the way",
            )
        ],
        now,
    )
    assert (await store.get_case(case.id)).status is TicketStatus.in_progress
    assert TicketEventKind.status_changed in await kinds(db, case.id)


async def test_s01_technician_note_then_fix_then_guest_told_proposes_the_close(
    db, store, playbook, now
):
    created = await run(
        store,
        playbook,
        guest(now, "No heating"),
        Analysis(category="new_issue", case_type_id="no_heating_hot_water", summary="Boiler F.28"),
        now,
    )
    case = await store.get_case(created.created[0])
    fix = next(t for t in case.tasks if t.kind is TaskKind.fix)
    # The technician is assigned (people lookup happens before reconcile; here set directly).
    row = await db.get(TaskRow, fix.id)
    row.assignee_ref, row.assignee_name = "tech-kowalczyk", "Haustechnik Kowalczyk"
    await db.flush()

    t1 = datetime(2026, 11, 28, 15, 45, tzinfo=UTC)
    note = NormalizedEvent(
        at=t1, kind=EventKind.technician_note, source="Haustechnik Kowalczyk",
        text="Zündelektrode defekt, Teil kommt Montag", actor_ref="tech-kowalczyk",
        reservation_id=RSV, unit_id=UNIT,
    )  # fmt: skip
    monday = datetime(2026, 11, 30, 7, 0, tzinfo=UTC)
    waiting = Analysis(
        category="status_update", summary="Part arrives Monday",
        task_status=TaskStatus.waiting, waiting_on="Spare part", due_at=monday,
    )  # fmt: skip
    await run(store, playbook, note, waiting, t1)
    row = await db.get(TaskRow, fix.id)
    assert (row.status, row.waiting_on, row.due_at) == (TaskStatus.waiting, "Spare part", monday)

    t2 = monday + timedelta(hours=4)
    fixed = NormalizedEvent(
        at=t2, kind=EventKind.technician_note, source="Haustechnik Kowalczyk",
        text="Repariert", actor_ref="tech-kowalczyk", reservation_id=RSV, unit_id=UNIT,
    )  # fmt: skip
    done = Analysis(
        category="resolution_signal", summary="Boiler repaired", task_status=TaskStatus.done
    )
    result = await run(store, playbook, fixed, done, t2)
    case = await store.get_case(case.id)
    assert case.fix_confirmed_at is not None and case.guest_informed_at is None
    assert case.status is not TicketStatus.close_proposed  # guest not told yet: no close
    assert [f.code for f in result.flags] == ["close_blocked"]

    t3 = t2 + timedelta(minutes=5)
    told = NormalizedEvent(
        at=t3, kind=EventKind.outbound_message, source="agent",
        text="Your heating works again", reservation_id=RSV, unit_id=UNIT,
    )  # fmt: skip
    await run(
        store,
        playbook,
        told,
        Analysis(category="status_update", ticket_number=case.number, summary="Told the guest"),
        t3,
    )
    case = await store.get_case(case.id)
    assert case.guest_informed_at is not None
    assert case.status is TicketStatus.close_proposed  # a person confirms: high priority
    # The close is proposed, not done: open tasks and the missing note stay on the record.
    assert any(b.startswith("Task not done") for b in closure_blockers(case))


async def test_a_low_priority_case_the_agent_resolved_closes_alone(db, store, playbook, now):
    created = await run(
        store,
        playbook,
        guest(now, "wifi?"),
        Analysis(category="question", case_type_id="house_info", summary="Sent the wifi details"),
        now,
    )
    case = await store.get_case(created.created[0])
    assert case.status is TicketStatus.resolved_by_agent
    assert case.resolution_note == "Sent the wifi details"
    assert closure_blockers(case) == []
    row = (await db.execute(select(Ticket).where(Ticket.id == case.id))).scalar_one()
    assert row.closed_at is not None


async def test_propose_close_with_open_work_never_resolves_silently(db, store, playbook, now):
    created = await run(
        store,
        playbook,
        guest(now, "no heat"),
        Analysis(category="new_issue", case_type_id="no_heating_hot_water"),
        now,
    )
    ticket_id = created.created[0]
    await store.apply(
        [ProposeClose(ticket_id=ticket_id, outcome="resolve", note="agent says done")], now
    )
    case = await store.get_case(ticket_id)
    assert case.status is TicketStatus.close_proposed  # downgraded: blockers exist
    event = (
        await db.execute(
            select(TicketEventRow).where(
                TicketEventRow.ticket_id == ticket_id,
                TicketEventRow.kind == TicketEventKind.close_proposed,
            )
        )
    ).scalar_one()
    assert event.data["blockers"]
    guest_task = next(t for t in case.tasks if t.kind is TaskKind.guest_contact)
    assert guest_task.is_open


async def test_creating_an_invalid_resolved_case_is_refused(store, now):
    bad = CreateCase(
        case_type_id=None, title="x", summary="x", scope=Scope.reservation, team="guest_comms",
        priority=Priority.low, status=TicketStatus.resolved, resolution_note="x",
        tasks=[
            TaskSpec(
                team="maintenance", kind=TaskKind.fix, title="Fix",
                blocks_closure=True, priority=Priority.low,
            )
        ],
        fix_confirmed=True, guest_informed=True, cause="test",
    )  # fmt: skip
    with pytest.raises(ValueError, match="cannot create a resolved case"):
        await store.apply([bad], now)


async def test_problem_reported_again_reopens_the_fix_task(db, store, playbook, now):
    created = await run(
        store,
        playbook,
        guest(now, "no heat"),
        Analysis(category="new_issue", case_type_id="no_heating_hot_water"),
        now,
    )
    case = await store.get_case(created.created[0])
    fix = next(t for t in case.tasks if t.kind is TaskKind.fix)
    await store.apply(
        [UpdateTask(ticket_id=case.id, task_id=fix.id, status=TaskStatus.done, cause="done")], now
    )
    later = now + timedelta(days=1)
    again = Analysis(
        category="new_issue",
        case_type_id="no_heating_hot_water",
        problem_persists=True,
        summary="still cold",
    )
    result = await run(store, playbook, guest(later, "still no heating"), again, later)
    case = await store.get_case(case.id)
    assert next(t for t in case.tasks if t.id == fix.id).status is TaskStatus.in_progress
    assert case.fix_confirmed_at is None
    assert [f.code for f in result.flags] == ["job_done_but_problem_persists"]
    assert TicketEventKind.reopened in await kinds(db, case.id)


async def test_reopen_after_the_guest_was_told_clears_both_closure_facts(db, store, playbook, now):
    created = await run(
        store, playbook, guest(now, "no heat"),
        Analysis(category="new_issue", case_type_id="no_heating_hot_water"), now,
    )  # fmt: skip
    case = await store.get_case(created.created[0])
    fix = next(t for t in case.tasks if t.kind is TaskKind.fix)
    await store.apply(
        [
            UpdateTask(ticket_id=case.id, task_id=fix.id, status=TaskStatus.done, cause="done"),
            SetFacts(ticket_id=case.id, fix_confirmed=True, guest_informed=True, cause="told"),
        ],
        now,
    )
    later = now + timedelta(days=1)
    again = Analysis(
        category="new_issue", case_type_id="no_heating_hot_water", problem_persists=True
    )
    await run(store, playbook, guest(later, "still no heat"), again, later)
    case = await store.get_case(case.id)
    assert case.fix_confirmed_at is None
    assert case.guest_informed_at is None
    event = (
        await db.execute(
            select(TicketEventRow).where(
                TicketEventRow.ticket_id == case.id,
                TicketEventRow.kind == TicketEventKind.reopened,
            )
        )
    ).scalar_one()
    assert event.data["cleared"] == ["fix_confirmed", "guest_informed"]


async def test_problem_back_after_a_proposed_close_reopens_the_case(db, store, playbook, now):
    created = await run(
        store, playbook, guest(now, "no heat"),
        Analysis(category="new_issue", case_type_id="no_heating_hot_water"), now,
    )  # fmt: skip
    ticket_id = created.created[0]
    await store.apply(
        [
            SetFacts(ticket_id=ticket_id, fix_confirmed=True, guest_informed=True, cause="told"),
            ProposeClose(ticket_id=ticket_id, outcome="propose", note="told the guest"),
        ],
        now,
    )
    assert (await store.get_case(ticket_id)).status is TicketStatus.close_proposed
    later = now + timedelta(days=1)
    again = Analysis(
        category="new_issue", case_type_id="no_heating_hot_water",
        problem_persists=True, summary="still cold",
    )  # fmt: skip
    result = await run(store, playbook, guest(later, "still cold"), again, later)
    case = await store.get_case(ticket_id)
    assert case.status is TicketStatus.open
    assert case.fix_confirmed_at is None and case.guest_informed_at is None
    assert [f.code for f in result.flags] == ["job_done_but_problem_persists"]
    assert TicketEventKind.reopened in await kinds(db, ticket_id)


async def test_override_recomputes_open_blocking_task_due_dates(db, store, playbook, now):
    created = await run(
        store, playbook, guest(now, "no heat"),
        Analysis(category="new_issue", case_type_id="no_heating_hot_water"), now,
    )  # fmt: skip
    ticket_id = created.created[0]
    override = PriorityOverride(priority=Priority.urgent, reason="Child at home")
    again = Analysis(
        category="new_issue", case_type_id="no_heating_hot_water", priority_override=override
    )
    await run(store, playbook, guest(now, "still no heat"), again, now)
    ticket = await db.get(Ticket, ticket_id)
    rows = (
        (
            await db.execute(
                select(TaskRow).where(
                    TaskRow.ticket_id == ticket_id, TaskRow.blocks_closure.is_(True)
                )
            )
        )
        .scalars()
        .all()
    )
    assert rows
    for row in rows:
        assert row.priority is Priority.urgent
        assert row.due_at == due_at(Priority.urgent, ticket.created_at, playbook.response_minutes)


async def test_building_emergency_links_the_flat_case_as_a_child(db, store, playbook, now):
    flat = await run(
        store,
        playbook,
        guest(now, "no heat"),
        Analysis(category="new_issue", case_type_id="no_heating_hot_water"),
        now,
    )
    parent = await run(
        store, playbook, guest(now, "whole building cold"),
        Analysis(
            category="new_issue", case_type_id="building_emergency", affected_unit_ids=[UNIT]
        ), now,
    )  # fmt: skip
    assert len(parent.created) == 1
    child_row = await db.get(Ticket, flat.created[0])
    await db.refresh(child_row)
    assert child_row.parent_id == parent.created[0]


async def test_link_to_new_without_a_create_is_an_error(store, now):
    with pytest.raises(ValueError, match="without a CreateCase"):
        await store.apply([LinkCase(parent="new", child_ticket_id=uuid.uuid4())], now)


async def test_a_note_with_no_open_case_becomes_a_case_for_a_person(db, store, playbook, now):
    technician = NormalizedEvent(
        at=now, kind=EventKind.technician_note, source="Unknown GmbH", text="hi",
        reservation_id=RSV, unit_id=UNIT,
    )  # fmt: skip
    result = await run(
        store, playbook, technician, Analysis(category="status_update", summary="hi"), now
    )
    assert result.flags == [] and len(result.created) == 1
    assert await kinds(db, result.created[0]) == [TicketEventKind.created]


async def test_a_question_with_no_case_type_opens_no_ticket(db, store, playbook, now):
    a = Analysis(category="question", case_type_id=None, summary="Blankets")
    result = await run(store, playbook, guest(now, "where are the extra blankets?"), a, now)
    assert result.created == [] and await count(db, Ticket) == 0


async def test_a_typed_question_the_agent_may_not_close_opens_a_case(db, store, playbook, now):
    a = Analysis(category="question", case_type_id="item_request", summary="Extra blankets")
    result = await run(store, playbook, guest(now, "can we get extra blankets?"), a, now)
    case = await store.get_case(result.created[0])
    assert case is not None and case.case_type == "item_request" and case.is_open


async def test_a_status_update_with_no_open_case_is_kept_for_a_person(db, store, playbook, now):
    a = Analysis(category="status_update", case_type_id="no_heating_hot_water", summary="News?")
    result = await run(store, playbook, guest(now, "any news?"), a, now)
    case = await store.get_case(result.created[0])
    assert case is not None and case.case_type is None and case.is_open


async def test_every_change_has_a_cause_in_the_audit_trail(db, store, playbook, now):
    await run(
        store,
        playbook,
        guest(now, "no heat"),
        Analysis(category="new_issue", case_type_id="no_heating_hot_water"),
        now,
    )
    causes = (await db.execute(select(TicketEventRow.cause))).scalars().all()
    assert causes and all(c.strip() for c in causes)


async def test_a_case_across_units_keeps_every_unit(db, store, playbook, now):
    other = "unt-04d1cfc2733a"  # Lindenhof Studio 11
    a = Analysis(
        category="new_issue", case_type_id="no_heating_hot_water", affected_unit_ids=[UNIT, other]
    )
    result = await run(store, playbook, guest(now, "no heat in both flats"), a, now)
    case = await store.get_case(result.created[0])
    assert case is not None
    assert case.unit_ids == sorted([UNIT, other])


async def test_owner_line_names_the_guest_owner_not_the_guest(db, store, playbook, now):
    from app.adapters.db.models import User
    from app.adapters.db.ticket_views import get_ticket
    from app.domain.auth import Role
    from app.domain.tasks import NOT_DECIDED

    result = await run(
        store,
        playbook,
        guest(now, "no heat"),
        Analysis(category="new_issue", case_type_id="no_heating_hot_water"),
        now,
    )
    ticket_id = result.created[0]
    detail = await get_ticket(db, ticket_id, playbook, now=now)
    assert detail is not None and detail.owner_line.endswith(f"Guest: {NOT_DECIDED}")

    owner = User(
        email="marco@arbiter.test",
        name="Marco",
        role=Role.specialist,
        team="guest_comms",
        password_hash="x",
    )
    db.add(owner)
    await db.flush()
    ticket = await db.get(Ticket, ticket_id)
    ticket.guest_owner_user_id = owner.id
    await db.commit()
    detail = await get_ticket(db, ticket_id, playbook, now=now)
    assert detail is not None and detail.owner_line.endswith(f"Guest: {owner.name}")
    assert "Anna" not in detail.owner_line


async def test_set_priority_recomputes_open_blocking_tasks(db, store, playbook, now):
    from app.domain.reconcile import SetPriority
    from app.domain.sla import due_at as sla_due_at

    result = await run(
        store,
        playbook,
        guest(now, "no heat"),
        Analysis(category="new_issue", case_type_id="no_heating_hot_water"),
        now,
    )
    ticket_id = result.created[0]
    await store.apply(
        [
            SetPriority(
                ticket_id=ticket_id,
                priority=Priority.urgent,
                reason="ill child",
                response_minutes=playbook.response_minutes,
            )
        ],
        now,
    )
    case = await store.get_case(ticket_id)
    assert case is not None and case.priority is Priority.urgent
    open_blocking = [t for t in case.tasks if t.blocks_closure and t.is_open]
    assert open_blocking
    expected = sla_due_at(Priority.urgent, case.created_at, playbook.response_minutes)
    for task in open_blocking:
        assert task.priority is Priority.urgent
        assert task.due_at == expected


async def test_the_board_shows_all_open_cases_and_fifty_closed(db, store, playbook, now):
    from app.domain.enums import CreatedBy

    await run(
        store,
        playbook,
        guest(now, "no heat"),
        Analysis(category="new_issue", case_type_id="no_heating_hot_water"),
        now,
    )
    for i in range(52):
        db.add(
            Ticket(
                number=100 + i,
                title=f"old {i}",
                scope=Scope.unit,
                status=TicketStatus.resolved_by_agent,
                priority=Priority.low,
                team="maintenance",
                created_by=CreatedBy.system,
                created_at=now - timedelta(days=30),
                updated_at=now - timedelta(hours=i + 1),
                closed_at=now - timedelta(hours=i + 1),
            )
        )
    await db.commit()
    board = await store.list_cases()
    closed = [c for c in board if not c.is_open]
    assert len(closed) == 50
    assert len([c for c in board if c.is_open]) == 1
    assert "old 51" not in {c.title for c in board}


async def test_events_come_back_in_write_order(db, store, playbook, now):
    from app.adapters.db.ticket_views import get_ticket
    from app.domain.reconcile import UpdateCase

    result = await run(
        store,
        playbook,
        guest(now, "no heat"),
        Analysis(category="new_issue", case_type_id="no_heating_hot_water"),
        now,
    )
    ticket_id = result.created[0]
    causes = [f"note {i}" for i in range(6)]
    for cause in causes:
        await store.apply([UpdateCase(ticket_id=ticket_id, note=cause, cause=cause)], now)
    detail = await get_ticket(db, ticket_id, playbook, now=now)
    assert detail is not None
    updated = [e.cause for e in detail.events if e.kind is TicketEventKind.updated]
    assert updated == causes
