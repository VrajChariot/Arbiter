"""Booking port: where a guest's stay lives and how a stay moves between units.

Arbiter's own booking state is authoritative only for Arbiter. The real calendar is the
Arbio PMS / channel manager; the demo adapter writes our reservations table."""

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Protocol

from app.domain.availability import HoldSpan, JobSpan, ReservationSpan
from app.domain.relocation import UnitFacts


class BookingError(Exception):
    """A move or release the booking state refuses."""


@dataclass(frozen=True)
class UnitRecord:
    id: str
    name: str
    address: str | None
    city: str | None
    raw: dict[str, Any]
    facts: UnitFacts


@dataclass(frozen=True)
class StayRecord:
    reservation_id: str
    unit_id: str
    check_in: date
    check_out: date
    guests: int
    guest_email: str | None


@dataclass(frozen=True)
class BookingSnapshot:
    units: list[UnitFacts]
    reservations: list[ReservationSpan]
    holds: list[HoldSpan]
    jobs: list[JobSpan]


class BookingPort(Protocol):
    async def stay(self, reservation_id: str) -> StayRecord: ...

    async def unit(self, unit_id: str) -> UnitRecord: ...

    async def snapshot(
        self, start: date, end: date, *, exclude_hold_ids: frozenset[uuid.UUID] = frozenset()
    ) -> BookingSnapshot: ...

    async def other_flat_same_guest(self, reservation_id: str) -> bool:
        """True when the same guest holds an overlapping stay in another unit (group split)."""
        ...

    async def move_reservation(
        self,
        reservation_id: str,
        new_unit_id: str,
        *,
        ticket_id: uuid.UUID,
        now: datetime,
        cause: str,
    ) -> None: ...

    async def release_hold(
        self, hold_id: uuid.UUID, *, ticket_id: uuid.UUID, now: datetime, cause: str
    ) -> None: ...
