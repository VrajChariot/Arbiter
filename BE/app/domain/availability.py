"""Can a unit be offered for a stay? Pure rules over spans; the adapter loads the rows."""

from dataclasses import dataclass
from datetime import date, datetime

from app.domain.enums import HoldStatus

CANCELLED = "cancelled"
FINISHED = "finished"


@dataclass(frozen=True)
class ReservationSpan:
    unit_id: str
    check_in: date
    check_out: date
    status: str


@dataclass(frozen=True)
class HoldSpan:
    unit_id: str
    status: HoldStatus
    placed_at: datetime


@dataclass(frozen=True)
class JobSpan:
    unit_id: str | None
    status: str
    scheduled_date: date


@dataclass(frozen=True)
class UnitState:
    offerable: bool
    held: bool
    reason: str | None  # held | booked | job_scheduled; None when offerable
    since: datetime | None  # when the hold was placed, if held


def unit_state(
    unit_id: str,
    start: date,
    end: date,
    *,
    reservations: list[ReservationSpan],
    holds: list[HoldSpan],
    jobs: list[JobSpan],
) -> UnitState:
    """A unit is offerable for [start, end) when it has no open hold, no live booking
    overlapping the window and no unfinished job scheduled inside it."""
    open_holds = [h for h in holds if h.unit_id == unit_id and h.status != HoldStatus.released]
    if open_holds:
        since = min(h.placed_at for h in open_holds)
        return UnitState(offerable=False, held=True, reason="held", since=since)
    if any(
        r.unit_id == unit_id and r.status != CANCELLED and r.check_in < end and r.check_out > start
        for r in reservations
    ):
        return UnitState(offerable=False, held=False, reason="booked", since=None)
    if any(
        j.unit_id == unit_id and j.status != FINISHED and start <= j.scheduled_date < end
        for j in jobs
    ):
        return UnitState(offerable=False, held=False, reason="job_scheduled", since=None)
    return UnitState(offerable=True, held=False, reason=None, since=None)
