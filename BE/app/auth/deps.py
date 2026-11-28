from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, WebSocket
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import SessionKind, User
from app.auth import sessions
from app.auth.cookies import GUEST_COOKIE, STAFF_COOKIE
from app.db import SessionLocal, get_db
from app.domain.auth import GuestPrincipal, Role, StaffMe

DbDep = Annotated[AsyncSession, Depends(get_db)]


def to_staff_me(user: User) -> StaffMe:
    return StaffMe(id=user.id, email=user.email, name=user.name, role=user.role, team=user.team)


async def _staff_from_cookie(db: AsyncSession, raw: str | None) -> StaffMe | None:
    session = await sessions.resolve(db, raw, SessionKind.staff)
    if session is None or session.user_id is None:
        return None
    user = await db.get(User, session.user_id)
    return to_staff_me(user) if user else None


async def current_staff(request: Request, db: DbDep) -> StaffMe:
    me = await _staff_from_cookie(db, request.cookies.get(STAFF_COOKIE))
    if me is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return me


CurrentStaff = Annotated[StaffMe, Depends(current_staff)]


def require_roles(*roles: Role) -> Callable[..., StaffMe]:
    def dependency(me: CurrentStaff) -> StaffMe:
        if me.role not in roles:
            raise HTTPException(status_code=403, detail="Forbidden")
        return me

    return dependency


async def current_guest(request: Request, db: DbDep) -> GuestPrincipal:
    session = await sessions.resolve(db, request.cookies.get(GUEST_COOKIE), SessionKind.guest)
    if session is None or session.reservation_id is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return GuestPrincipal(reservation_id=session.reservation_id)


CurrentGuest = Annotated[GuestPrincipal, Depends(current_guest)]


async def ws_staff(websocket: WebSocket) -> StaffMe | None:
    """Resolves the staff principal for a WebSocket. Closes with 4401 *before* accept on failure."""
    async with SessionLocal() as db:
        me = await _staff_from_cookie(db, websocket.cookies.get(STAFF_COOKIE))
    if me is None:
        await websocket.close(code=4401)
    return me


async def ws_guest(websocket: WebSocket) -> GuestPrincipal | None:
    async with SessionLocal() as db:
        session = await sessions.resolve(db, websocket.cookies.get(GUEST_COOKIE), SessionKind.guest)
        reservation_id = session.reservation_id if session else None
    if reservation_id is None:
        await websocket.close(code=4401)
        return None
    return GuestPrincipal(reservation_id=reservation_id)
