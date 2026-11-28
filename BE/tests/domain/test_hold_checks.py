from datetime import timedelta

from app.domain.checks import HoldFacts, IssueCode, hold_issues
from app.domain.enums import HoldStatus
from tests.domain.conftest import NOW, make_case


def codes(issues):
    return [i.code for i in issues]


def test_no_holds_no_issues(playbook):
    assert hold_issues(make_case(playbook), [], moved_without_hold=False, now=NOW) == []


def test_occupied_held_unit_is_flagged(playbook):
    facts = HoldFacts(
        status=HoldStatus.active, placed_at=NOW, max_age_hours=None, unit_occupied=True
    )
    out = hold_issues(make_case(playbook), [facts], moved_without_hold=False, now=NOW)
    assert codes(out) == [IssueCode.held_unit_occupied]


def test_old_hold_is_overdue_but_fresh_hold_is_not(playbook):
    old = HoldFacts(
        status=HoldStatus.release_proposed,
        placed_at=NOW - timedelta(hours=25),
        max_age_hours=24,
        unit_occupied=False,
    )
    fresh = old.model_copy(update={"placed_at": NOW - timedelta(hours=1)})
    case = make_case(playbook)
    assert codes(hold_issues(case, [old], moved_without_hold=False, now=NOW)) == [
        IssueCode.hold_overdue
    ]
    assert hold_issues(case, [fresh], moved_without_hold=False, now=NOW) == []


def test_released_hold_is_ignored(playbook):
    released = HoldFacts(
        status=HoldStatus.released,
        placed_at=NOW - timedelta(days=3),
        max_age_hours=24,
        unit_occupied=True,
    )
    assert hold_issues(make_case(playbook), [released], moved_without_hold=False, now=NOW) == []


def test_moved_guest_without_hold_is_flagged(playbook):
    out = hold_issues(make_case(playbook), [], moved_without_hold=True, now=NOW)
    assert codes(out) == [IssueCode.moved_guest_without_hold]
