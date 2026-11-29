"""`rings_staff`: when a handoff on a live voice call rings staff and when it stays written."""

import pytest

from app.domain.enums import Priority
from app.use_cases.calls import rings_staff


@pytest.mark.parametrize(
    "facts",
    [
        {"emergency": True},
        {"agent_error": True},
        {"guest_asked": True},
        {"relocation_needs_person": True},
        {"escalation_applies": True},
        {"priority": Priority.high},
        {"priority": Priority.urgent},
    ],
)
def test_needed_handoffs_ring(facts):
    assert rings_staff(**facts) is True


@pytest.mark.parametrize("priority", [Priority.low, Priority.medium])
def test_routine_follow_up_does_not_ring(priority):
    assert rings_staff(priority=priority) is False


def test_nothing_known_is_routine():
    assert rings_staff() is False


def test_any_single_reason_is_enough_on_a_low_priority_case():
    assert rings_staff(priority=Priority.low, guest_asked=True) is True
    assert rings_staff(priority=Priority.low, escalation_applies=True) is True
