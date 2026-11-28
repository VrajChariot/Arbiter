"""Booking adapter: reads stays and units, moves a reservation between units, releases a hold.

A move is an UPDATE of reservations.unit_id plus a `reservation_moved` ticket event."""

import uuid
from datetime import date, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import Job, Reservation, TicketEventRow, Unit, UnitHold
from app.domain.availability import HoldSpan, JobSpan, ReservationSpan
from app.domain.enums import EventActor, HoldStatus, TicketEventKind
from app.domain.relocation import UnitFacts
from app.ports.booking import BookingError, BookingSnapshot, StayRecord, UnitRecord

LIVE_RESERVATION_STATUSES = ("pre_checkin", "confirmed", "during_stay")


def _num(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def unit_facts(row: Unit) -> UnitFacts:
    layers: dict[str, Any] = row.raw or {}
    raw: dict[str, Any] = layers.get("unit") or layers
    profile: dict[str, Any] = raw.get("profile") or {}
    parent = str(raw.get("parent") or "")
    parts = parent.split(".")
    beds = profile.get("beds") or []
    return UnitFacts(
        id=row.id,
        name=row.name,
        building=row.building,
        property_id=".".join(parts[:2]) if len(parts) >= 2 else None,
        city=parts[0] if parts and parts[0] else None,
        unit_type=profile.get("unitType"),
        category=raw.get("category") or raw.get("listingType"),
        capacity=int(raw.get("maxOccupancy") or 0),
        beds=len(beds) if isinstance(beds, list) else 0,
        area=_num(profile.get("area")),
    )


class PostgresBooking:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def stay(self, reservation_id: str) -> StayRecord:
        row = await self.db.get(Reservation, reservation_id)
        if row is None:
            raise BookingError("unknown reservation")
        composition = (row.raw or {}).get("guest", {}).get("composition") or {}
        email = ((row.raw or {}).get("guest") or {}).get("email")
        return StayRecord(
            reservation_id=row.id,
            unit_id=row.unit_id,
            check_in=row.check_in,
            check_out=row.check_out,
            guests=int(composition.get("numberOfGuests") or 1),
            guest_email=email.strip().lower() if email else None,
        )

    async def unit(self, unit_id: str) -> UnitRecord:
        row = await self.db.get(Unit, unit_id)
        if row is None:
            raise BookingError("unknown unit")
        return UnitRecord(
            id=row.id,
            name=row.name,
            address=row.address,
            city=row.city,
            raw=row.raw or {},
            facts=unit_facts(row),
        )

    async def snapshot(
        self, start: date, end: date, *, exclude_hold_ids: frozenset[uuid.UUID] = frozenset()
    ) -> BookingSnapshot:
        units = (await self.db.execute(sa.select(Unit))).scalars().all()
        reservations = (
            (
                await self.db.execute(
                    sa.select(Reservation).where(
                        Reservation.check_in < end,
                        Reservation.check_out > start,
                        Reservation.status.in_(LIVE_RESERVATION_STATUSES),
                    )
                )
            )
            .scalars()
            .all()
        )
        holds = (
            (
                await self.db.execute(
                    sa.select(UnitHold).where(UnitHold.status != HoldStatus.released)
                )
            )
            .scalars()
            .all()
        )
        jobs = (
            (
                await self.db.execute(
                    sa.select(Job).where(
                        Job.scheduled_date.is_not(None),
                        Job.scheduled_date >= start,
                        Job.scheduled_date < end,
                    )
                )
            )
            .scalars()
            .all()
        )
        return BookingSnapshot(
            units=[unit_facts(u) for u in units],
            reservations=[
                ReservationSpan(r.unit_id, r.check_in, r.check_out, r.status) for r in reservations
            ],
            holds=[
                HoldSpan(h.unit_id, h.status, h.placed_at)
                for h in holds
                if h.id not in exclude_hold_ids
            ],
            jobs=[
                JobSpan(j.unit_id, j.status, j.scheduled_date)
                for j in jobs
                if j.scheduled_date is not None
            ],
        )

    async def other_flat_same_guest(self, reservation_id: str) -> bool:
        me = await self.db.get(Reservation, reservation_id)
        if me is None:
            return False
        email = ((me.raw or {}).get("guest") or {}).get("email")
        if not email:
            return False
        rows = (
            (
                await self.db.execute(
                    sa.select(Reservation).where(
                        Reservation.id != me.id,
                        Reservation.unit_id != me.unit_id,
                        Reservation.check_in < me.check_out,
                        Reservation.check_out > me.check_in,
                        Reservation.status.in_(LIVE_RESERVATION_STATUSES),
                    )
                )
            )
            .scalars()
            .all()
        )
        wanted = email.strip().lower()
        return any(
            (((r.raw or {}).get("guest") or {}).get("email") or "").strip().lower() == wanted
            for r in rows
        )

    async def move_reservation(
        self,
        reservation_id: str,
        new_unit_id: str,
        *,
        ticket_id: uuid.UUID,
        now: datetime,
        cause: str,
    ) -> None:
        row = await self.db.get(Reservation, reservation_id)
        if row is None:
            raise BookingError("unknown reservation")
        old = row.unit_id
        row.unit_id = new_unit_id
        self.db.add(
            TicketEventRow(
                ticket_id=ticket_id,
                at=now,
                actor=EventActor.agent,
                kind=TicketEventKind.reservation_moved,
                cause=cause,
                data={
                    "reservation_id": reservation_id,
                    "from_unit_id": old,
                    "to_unit_id": new_unit_id,
                },
            )
        )
        await self.db.flush()

    async def release_hold(
        self, hold_id: uuid.UUID, *, ticket_id: uuid.UUID, now: datetime, cause: str
    ) -> None:
        row = await self.db.get(UnitHold, hold_id)
        if row is None:
            raise BookingError("unknown hold")
        row.status = HoldStatus.released
        row.released_at = now
        self.db.add(
            TicketEventRow(
                ticket_id=ticket_id,
                at=now,
                actor=EventActor.agent,
                kind=TicketEventKind.hold_released,
                cause=cause,
                data={"hold_id": str(hold_id), "unit_id": row.unit_id},
            )
        )
        await self.db.flush()
