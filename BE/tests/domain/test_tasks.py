from datetime import UTC, datetime

import pytest

from app.domain.enums import Priority, TaskKind, TaskStatus, TicketStatus
from app.domain.sla import due_at, end_of_working_day
from app.domain.tasks import (
    NOT_DECIDED,
    can_resolve,
    closure_blockers,
    derived_status,
    expand_case,
    fix_tasks,
    owner_line,
)
from tests.domain.conftest import NOW, make_case, set_status, task_of

TEAMS = {"property_management": "Property Management", "maintenance": "Technician"}


def test_expand_case_splits_decision_from_execution(playbook, now):
    case_type = playbook.case("wifi_internet")
    specs = expand_case(case_type, Priority.high, now, playbook.response_minutes)
    by_team = {(s.team, s.kind) for s in specs}
    # Property Management decides, the technician fixes, Guest Communication stays with the guest.
    assert ("property_management", TaskKind.approval) in by_team
    assert ("maintenance", TaskKind.fix) in by_team
    assert ("guest_comms", TaskKind.guest_contact) in by_team
    assert all(s.blocks_closure for s in specs)


def test_a_unit_defect_keeps_only_the_guests_side_on_the_guest_ticket(playbook, now):
    case_type = playbook.case("no_heating_hot_water")
    guest = expand_case(case_type, Priority.high, now, playbook.response_minutes)
    # No on-site work and no property-management task: that is the unit fix ticket's job.
    assert {(s.team, s.kind) for s in guest} == {
        ("guest_comms", TaskKind.guest_contact),
        ("guest_experience", TaskKind.info),
    }
    # Guest Experience is only informed: it never blocks closure.
    assert all(not s.blocks_closure for s in guest if s.kind is TaskKind.info)

    fix = fix_tasks(case_type, Priority.high, now, playbook.response_minutes)
    assert [(s.team, s.kind) for s in fix] == [("maintenance", TaskKind.fix)]
    assert not fix[0].blocks_closure  # the property manager's confirmation is the gate


def test_guest_comms_owned_case_has_one_task_for_the_guest(playbook, now):
    specs = expand_case(playbook.case("house_info"), Priority.low, now, playbook.response_minutes)
    assert [(s.team, s.kind) for s in specs] == [("guest_comms", TaskKind.guest_contact)]


def test_due_times_follow_the_priority(playbook):
    rm = playbook.response_minutes
    sat_10 = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)
    assert due_at(Priority.urgent, sat_10, rm) == sat_10
    assert (due_at(Priority.high, sat_10, rm) - sat_10).total_seconds() == 2 * 3600
    assert (due_at(Priority.low, sat_10, rm) - sat_10).total_seconds() == 24 * 3600


@pytest.mark.parametrize(
    ("created", "expected_local"),
    [
        (datetime(2026, 11, 26, 10, 0, tzinfo=UTC), (2026, 11, 26)),  # Thursday morning: same day
        (
            datetime(2026, 11, 26, 17, 30, tzinfo=UTC),
            (2026, 11, 27),
        ),  # Thursday 18:30 Berlin: Friday
        (datetime(2026, 11, 27, 17, 30, tzinfo=UTC), (2026, 11, 30)),  # Friday evening: Monday
        (datetime(2026, 11, 28, 9, 0, tzinfo=UTC), (2026, 11, 30)),  # Saturday: Monday
    ],
)
def test_medium_priority_is_due_at_the_end_of_the_working_day(created, expected_local):
    due = end_of_working_day(created)
    assert (due.year, due.month, due.day) == expected_local
    assert (due.hour, due.minute) == (18, 0)


def test_a_case_cannot_resolve_without_both_facts(playbook):
    case = make_case(playbook)
    for task in case.tasks:
        set_status(task, TaskStatus.done)
    case.resolution_note = "Boiler repaired"
    assert "The fix is not confirmed" in closure_blockers(case)
    case.fix_confirmed_at = NOW
    assert closure_blockers(case) == ["The guest has not been told"]
    case.guest_informed_at = NOW
    assert can_resolve(case)


def test_closure_is_blocked_by_open_tasks_missing_note_and_holds(playbook):
    case = make_case(playbook)
    case.fix_confirmed_at = case.guest_informed_at = NOW
    blockers = closure_blockers(case)
    assert any(b.startswith("Task not done") for b in blockers)
    assert "There is no resolution note" in blockers
    for task in case.tasks:
        set_status(task, TaskStatus.done)
    case.resolution_note = "ok"
    case.has_active_hold = True
    assert closure_blockers(case) == ["unit hold not released"]


def test_info_tasks_never_block_closure(playbook):
    case = make_case(playbook, "no_heating_hot_water")
    for task in case.tasks:
        if task.blocks_closure:
            set_status(task, TaskStatus.done)
    case.fix_confirmed_at = case.guest_informed_at = NOW
    case.resolution_note = "ok"
    assert any(t.is_open for t in case.tasks)  # the info task is still open
    assert can_resolve(case)


def test_derived_status(playbook):
    case = make_case(playbook)
    assert derived_status(case) is TicketStatus.open
    set_status(task_of(case, TaskKind.fix), TaskStatus.in_progress)
    assert derived_status(case) is TicketStatus.in_progress
    for task in case.open_blocking_tasks():
        set_status(task, TaskStatus.waiting)
    assert derived_status(case) is TicketStatus.waiting


def test_owner_line_names_both_owners(playbook):
    case = make_case(playbook, guest_owner_name="Lena Hartmann")
    fix = task_of(case, TaskKind.fix)
    fix.assignee_name = "Haustechnik Kowalczyk"
    assert (
        owner_line(case, TEAMS) == "Fix: Technician · Haustechnik Kowalczyk · Guest: Lena Hartmann"
    )


def test_owner_line_never_leaves_a_segment_blank(playbook):
    case = make_case(playbook)
    for task in case.tasks:
        set_status(task, TaskStatus.done)
    assert owner_line(case, TEAMS) == f"Fix: {NOT_DECIDED} · Guest: {NOT_DECIDED}"
