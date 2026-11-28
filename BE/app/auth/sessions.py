import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import AuthSession, SessionKind
from app.auth.tokens import hash_token, new_token

STAFF_TTL = timedelta(hours=12)


def _now() -> datetime:
    return datetime.now(UTC)


async def create_staff_session(db: AsyncSession, user_id: uuid.UUID) -> tuple[str, datetime]:
    raw, digest = new_token()
    expires_at = _now() + STAFF_TTL
    db.add(
        AuthSession(
            token_hash=digest, kind=SessionKind.staff, user_id=user_id, expires_at=expires_at
        )
    )
    await db.flush()
    return raw, expires_at


async def create_guest_session(
    db: AsyncSession, reservation_id: str, expires_at: datetime, link_id: uuid.UUID
) -> tuple[str, datetime]:
    raw, digest = new_token()
    db.add(
        AuthSession(
            token_hash=digest,
            kind=SessionKind.guest,
            reservation_id=reservation_id,
            link_id=link_id,
            expires_at=expires_at,
        )
    )
    await db.flush()
    return raw, expires_at


async def resolve(db: AsyncSession, raw: str | None, kind: SessionKind) -> AuthSession | None:
    """Returns the session, or None if missing, revoked, expired or of the wrong kind."""
    if not raw:
        return None
    row = (
        await db.execute(
            select(AuthSession).where(
                AuthSession.token_hash == hash_token(raw),
                AuthSession.kind == kind,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > _now(),
            )
        )
    ).scalar_one_or_none()
    return row


async def revoke(db: AsyncSession, raw: str | None) -> None:
    if not raw:
        return
    await db.execute(
        update(AuthSession)
        .where(AuthSession.token_hash == hash_token(raw), AuthSession.revoked_at.is_(None))
        .values(revoked_at=_now())
    )


async def revoke_for_link(db: AsyncSession, link_id: uuid.UUID) -> None:
    """Ends every guest session that was exchanged from this link."""
    await db.execute(
        update(AuthSession)
        .where(AuthSession.link_id == link_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=_now())
    )


async def revoke_for_user(db: AsyncSession, user_id: uuid.UUID) -> None:
    """Ends every staff session of a user (role change, removal)."""
    await db.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=_now())
    )
