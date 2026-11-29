from datetime import UTC, datetime, timedelta

import pytest

from app.domain.checks import (
    CheckContext,
    CleaningFacts,
    IssueCode,
    find_issues,
    promises_wait_without_time,
)
from app.domain.enums import Priority, TaskKind, TaskStatus, TicketStatus
from tests.domain.conftest import NOW, make_case, set_status, task_of


def codes(case, playbook, context=None, now=NOW):
    return [i.code for i in find_issues(case, playbook, context or CheckContext(), now)]


def test_closed_without_telling_the_guest(playbook):
    case = make_case(playbook, status=TicketStatus.close_proposed)
    assert IssueCode.closed_without_guest_informed in codes(case, playbook)
    case.guest_informed_at = NOW
    assert IssueCode.closed_without_guest_informed not in codes(case, playbook)


@pytest.mark.parametrize(
    "text",
    [
        "A technician will be there soon.",
        "Wir melden uns bald bei dir.",
        "Ich kümmere mich so schnell wie möglich darum.",
    ],
)
def test_waiting_without_a_time_is_flagged(text):
    assert promises_wait_without_time(text)


@pytest.mark.parametrize(
    "text",
    [
        "The technician comes today at 16:00.",
        "I will write again within 30 minutes.",
        "Der Techniker kommt bald, heute um 16 Uhr.",
        "Your flat is ready.",
        None,
    ],
)
def test_waiting_with_a_time_is_fine(text):
    assert not promises_wait_without_time(text)


def test_guest_waiting_issue_comes_from_the_last_message(playbook):
    case = make_case(playbook)
    ctx = CheckContext(last_guest_facing_message="Someone will contact you soon.")
    assert IssueCode.guest_waiting_without_time in codes(case, playbook, ctx)


def test_task_without_owner_only_after_fifteen_minutes(playbook):
    case = make_case(playbook)
    assert IssueCode.task_without_owner not in codes(case, playbook, now=NOW + timedelta(minutes=5))
    late = codes(case, playbook, now=NOW + timedelta(minutes=16))
    assert IssueCode.task_without_owner in late
    fix = task_of(case, TaskKind.fix)
    fix.assignee_ref = "tech"
    owned = find_issues(case, playbook, CheckContext(), NOW + timedelta(minutes=16))
    assert fix.id not in [i.task_id for i in owned if i.code is IssueCode.task_without_owner]


def test_overdue_task(playbook):
    case = make_case(playbook, priority=Priority.high)  # due two hours after NOW
    assert IssueCode.task_overdue not in codes(case, playbook, now=NOW + timedelta(hours=1))
    issues = find_issues(case, playbook, CheckContext(), NOW + timedelta(hours=3))
    assert {i.task_id for i in issues if i.code is IssueCode.task_overdue} >= {
        task_of(case, TaskKind.fix).id
    }


def test_done_tasks_are_never_overdue(playbook):
    case = make_case(playbook)
    for task in case.tasks:
        set_status(task, TaskStatus.done)
    assert IssueCode.task_overdue not in codes(case, playbook, now=NOW + timedelta(days=2))


def test_open_case_with_no_open_task_has_no_next_step(playbook):
    case = make_case(playbook)
    for task in case.tasks:
        set_status(task, TaskStatus.done)
    assert IssueCode.no_next_step in codes(case, playbook)
    case.status = TicketStatus.close_proposed  # a person is meant to confirm: that is the next step
    assert IssueCode.no_next_step not in codes(case, playbook)


def test_cleaning_before_checkout_on_the_same_day(playbook):
    case = make_case(playbook)
    checkout = datetime(2026, 11, 28, 13, 0, tzinfo=UTC)  # moved from 11:00 to 13:00
    ctx = CheckContext(
        cleaning=CleaningFacts(
            checkout_at=checkout, departure_cleaning_at=checkout - timedelta(hours=2)
        )
    )
    assert codes(case, playbook, ctx).count(IssueCode.cleaning_not_moved_with_checkout) == 1
    ok = CheckContext(cleaning=CleaningFacts(checkout_at=checkout, departure_cleaning_at=checkout))
    assert IssueCode.cleaning_not_moved_with_checkout not in codes(case, playbook, ok)


def test_old_departure_cleaning_after_an_extension(playbook):
    case = make_case(playbook)
    ctx = CheckContext(
        cleaning=CleaningFacts(
            checkout_at=datetime(2026, 12, 7, 11, 0, tzinfo=UTC),  # extended to 7 Dec
            departure_cleaning_at=datetime(2026, 11, 30, 11, 0, tzinfo=UTC),  # still on 30 Nov
        )
    )
    found = codes(case, playbook, ctx)
    assert IssueCode.departure_cleaning_after_extension in found
    assert IssueCode.cleaning_not_moved_with_checkout not in found


def test_no_cleaning_planned_is_not_an_issue(playbook):
    case = make_case(playbook)
    ctx = CheckContext(
        cleaning=CleaningFacts(
            checkout_at=datetime(2026, 12, 7, tzinfo=UTC), departure_cleaning_at=None
        )
    )
    assert IssueCode.departure_cleaning_after_extension not in codes(case, playbook, ctx)


def test_task_with_a_team_the_playbook_does_not_name(playbook):
    case = make_case(playbook)
    fix = task_of(case, TaskKind.fix)
    fix.team = "finops"
    issues = find_issues(case, playbook, CheckContext(), NOW)
    assert [i.task_id for i in issues if i.code is IssueCode.request_with_wrong_team] == [fix.id]


@pytest.mark.parametrize(
    ("status", "repeat", "flagged"),
    [
        (TicketStatus.open, True, True),
        (TicketStatus.open, False, False),
        (TicketStatus.resolved, True, False),
    ],
)
def test_a_repeat_of_a_closed_problem_on_the_unit_is_flagged_only_while_open(
    playbook, status, repeat, flagged
):
    case = make_case(playbook)
    case.status = status
    ctx = CheckContext(repeat_of_closed_case=repeat)
    assert (IssueCode.repeat_issue_on_unit in codes(case, playbook, ctx)) is flagged
