from datetime import timedelta

import pytest

from app.agent.guard import reply_problem
from app.runtime.scheduler import chase_step


@pytest.mark.parametrize(
    ("minutes", "step"),
    [
        (0, None),
        (14, None),
        (15, 0),
        (74, 0),
        (75, 1),
        (134, 1),
        (135, 2),
        (195, 3),
    ],
)
def test_chase_step_schedule(minutes: int, step: int | None):
    assert chase_step(timedelta(minutes=minutes)) == step


@pytest.mark.parametrize(
    "text",
    [
        "The case ARB-1042 is being worked on.",
        "We will refund 120 EUR shortly.",
        "A technician arrives within 2 hours.",
        "Der Techniker kommt innerhalb von 3 Stunden.",
        "Your request is in close_proposed state.",
    ],
)
def test_guest_update_text_is_blocked_when_it_leaks_or_promises(text: str, playbook):
    assert reply_problem(text, playbook) is not None


def test_plain_status_line_passes(playbook):
    text = "We are checking the heating with a technician and will update you soon."
    assert reply_problem(text, playbook) is None
