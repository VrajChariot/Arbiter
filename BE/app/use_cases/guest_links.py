import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import Guest, GuestAccessLink, Reservation, Unit
from app.auth import sessions
from app.auth.tokens import hash_token, new_token
from app.config import get_settings
from app.domain.auth import GuestBooking, GuestDemoAccount, GuestMe

CANCELLED = "cancelled"


class ReservationNotFound(Exception):
    pass


class ReservationCancelled(Exception):
    pass


class LinkInvalid(Exception):
    pass


def link_expiry(check_out: date, now: datetime | None = None) -> datetime:
    """max(check-out + 1 day at 12:00 UTC, now + 7 days) so demo links work for past mock dates."""
    now = now or datetime.now(UTC)
    after_stay = datetime.combine(check_out + timedelta(days=1), time(12, 0), tzinfo=UTC)
    return max(after_stay, now + timedelta(days=7))


async def _new_link(
    db: AsyncSession, reservation_id: str, created_by: uuid.UUID | None
) -> tuple[GuestAccessLink, str]:
    """Adds an unexpired link row for a live reservation. Returns (link, raw token)."""
    reservation = await db.get(Reservation, reservation_id)
    if reservation is None:
        raise ReservationNotFound(reservation_id)
    if reservation.status == CANCELLED:
        raise ReservationCancelled(reservation_id)
    raw, digest = new_token()
    link = GuestAccessLink(
        reservation_id=reservation_id,
        token_hash=digest,
        expires_at=link_expiry(reservation.check_out),
        created_by=created_by,
    )
    db.add(link)
    await db.flush()
    return link, raw


async def issue_guest_link(
    db: AsyncSession, reservation_id: str, created_by: uuid.UUID | None
) -> str:
    _, raw = await _new_link(db, reservation_id, created_by)
    return f"{get_settings().app_base_url}/g/{raw}"


async def demo_login(db: AsyncSession, reservation_id: str, now: datetime) -> tuple[str, datetime]:
    """Simulated sign-in for the demo picker: a fresh link (no creator), then a guest session."""
    link, _ = await _new_link(db, reservation_id, None)
    reservation = await db.get(Reservation, reservation_id)
    assert reservation is not None
    return await sessions.create_guest_session(
        db, reservation_id, link_expiry(reservation.check_out, now), link.id
    )


async def exchange_guest_link(db: AsyncSession, raw_token: str) -> tuple[str, datetime, str]:
    """Returns (session_token, expires_at, reservation_id). Raises LinkInvalid.

    A link for a reservation cancelled since issue is refused like a revoked one.
    """
    link = (
        await db.execute(
            select(GuestAccessLink)
            .join(Reservation, Reservation.id == GuestAccessLink.reservation_id)
            .where(
                GuestAccessLink.token_hash == hash_token(raw_token),
                GuestAccessLink.revoked_at.is_(None),
                GuestAccessLink.expires_at > datetime.now(UTC),
                Reservation.status != CANCELLED,
            )
        )
    ).scalar_one_or_none()
    if link is None:
        raise LinkInvalid
    raw, expires_at = await sessions.create_guest_session(
        db, link.reservation_id, link.expires_at, link.id
    )
    return raw, expires_at, link.reservation_id


async def revoke_guest_link(db: AsyncSession, link_id: uuid.UUID) -> None:
    """Revokes the link and ends every guest session exchanged from it."""
    await db.execute(
        update(GuestAccessLink)
        .where(GuestAccessLink.id == link_id, GuestAccessLink.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
    await sessions.revoke_for_link(db, link_id)


async def guest_me(db: AsyncSession, reservation_id: str) -> GuestMe:
    row = (
        await db.execute(
            select(Reservation, Guest, Unit)
            .join(Guest, Guest.id == Reservation.guest_id)
            .join(Unit, Unit.id == Reservation.unit_id)
            .where(Reservation.id == reservation_id)
        )
    ).one()
    reservation, guest, unit = row
    return GuestMe(
        reservation_id=reservation.id,
        guest_name=guest.name,
        unit_name=unit.name,
        language=guest.language,
        check_in=reservation.check_in,
        check_out=reservation.check_out,
    )


def _stay_kind(reservation: Reservation, today: date) -> Literal["in_house", "upcoming", "past"]:
    if reservation.check_out <= today:
        return "past"
    if reservation.check_in <= today:
        return "in_house"
    return "upcoming"


async def demo_accounts(db: AsyncSession, today: date) -> list[GuestDemoAccount]:
    """Mock reservations for the demo picker: in-house, then upcoming, then past. Limit 20."""
    rows = (
        await db.execute(
            select(Reservation, Guest, Unit)
            .join(Guest, Guest.id == Reservation.guest_id)
            .join(Unit, Unit.id == Reservation.unit_id)
            .where(Reservation.status != CANCELLED)
        )
    ).all()
    accounts = [
        GuestDemoAccount(
            reservation_id=reservation.id,
            guest_name=guest.name,
            unit_name=unit.name,
            check_in=reservation.check_in,
            check_out=reservation.check_out,
            stay=_stay_kind(reservation, today),
            language=guest.language,
        )
        for reservation, guest, unit in rows
    ]

    def order(account: GuestDemoAccount) -> tuple[int, int]:
        if account.stay == "in_house":
            return (0, account.check_in.toordinal())
        if account.stay == "upcoming":
            return (1, account.check_in.toordinal())
        return (2, -account.check_out.toordinal())

    return sorted(accounts, key=order)[:20]


async def guest_booking(db: AsyncSession, reservation_id: str) -> GuestBooking:
    row = (
        await db.execute(
            select(Reservation, Guest, Unit)
            .join(Guest, Guest.id == Reservation.guest_id)
            .join(Unit, Unit.id == Reservation.unit_id)
            .where(Reservation.id == reservation_id)
        )
    ).one_or_none()
    if row is None:
        raise ReservationNotFound(reservation_id)
    reservation, guest, unit = row
    raw = reservation.raw or {}
    composition = (raw.get("guest") or {}).get("composition") or {}
    name_parts = guest.name.split()
    return GuestBooking(
        reservation_id=reservation.id,
        guest_first_name=name_parts[0] if name_parts else guest.name,
        unit_name=unit.name,
        address=unit.address or "",
        city=unit.city or "",
        check_in=reservation.check_in,
        check_out=reservation.check_out,
        nights=(reservation.check_out - reservation.check_in).days,
        guests=int(composition.get("numberOfGuests") or 0),
        language=guest.language,
    )
