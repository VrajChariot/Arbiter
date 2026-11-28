import uuid
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import Guest, GuestAccessLink, Reservation, Unit
from app.auth import sessions
from app.auth.tokens import hash_token, new_token
from app.config import get_settings
from app.domain.auth import GuestMe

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


async def issue_guest_link(
    db: AsyncSession, reservation_id: str, created_by: uuid.UUID | None
) -> str:
    reservation = await db.get(Reservation, reservation_id)
    if reservation is None:
        raise ReservationNotFound(reservation_id)
    if reservation.status == CANCELLED:
        raise ReservationCancelled(reservation_id)
    raw, digest = new_token()
    db.add(
        GuestAccessLink(
            reservation_id=reservation_id,
            token_hash=digest,
            expires_at=link_expiry(reservation.check_out),
            created_by=created_by,
        )
    )
    await db.flush()
    return f"{get_settings().app_base_url}/g/{raw}"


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
