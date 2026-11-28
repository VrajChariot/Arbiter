from datetime import UTC, date, datetime

from app.domain.availability import HoldSpan, JobSpan, ReservationSpan, unit_state
from app.domain.enums import HoldStatus

D1, D5 = date(2026, 12, 1), date(2026, 12, 5)
PLACED = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)


def state(**kw):
    base = {"reservations": [], "holds": [], "jobs": []}
    base.update(kw)
    return unit_state("u1", D1, D5, **base)


def test_free_unit_is_offerable():
    assert state().offerable


def test_open_hold_blocks_and_reports_since():
    s = state(holds=[HoldSpan("u1", HoldStatus.release_proposed, PLACED)])
    assert not s.offerable and s.held and s.reason == "held" and s.since == PLACED


def test_released_hold_does_not_block():
    assert state(holds=[HoldSpan("u1", HoldStatus.released, PLACED)]).offerable


def test_overlapping_live_booking_blocks_but_cancelled_does_not():
    booked = ReservationSpan("u1", date(2026, 12, 3), date(2026, 12, 8), "confirmed")
    assert state(reservations=[booked]).reason == "booked"
    cancelled = ReservationSpan("u1", date(2026, 12, 3), date(2026, 12, 8), "cancelled")
    assert state(reservations=[cancelled]).offerable


def test_checkout_on_window_start_does_not_overlap():
    before = ReservationSpan("u1", date(2026, 11, 25), D1, "completed")
    assert state(reservations=[before]).offerable


def test_unfinished_job_inside_window_blocks():
    assert state(jobs=[JobSpan("u1", "not_started", date(2026, 12, 2))]).reason == "job_scheduled"
    assert state(jobs=[JobSpan("u1", "finished", date(2026, 12, 2))]).offerable
    assert state(jobs=[JobSpan("u2", "not_started", date(2026, 12, 2))]).offerable
