import uuid
from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import SessionKind, Ticket, User
from app.auth import sessions
from app.auth.cookies import GUEST_COOKIE, STAFF_COOKIE
from app.db import SessionLocal, get_db
from app.domain.auth import GuestPrincipal, Role, StaffMe
from app.domain.enums import TicketStatus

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


StaffRead = Annotated[StaffMe, Depends(require_roles(Role.specialist, Role.manager))]


async def _ticket_for_staff(ticket_id: uuid.UUID, me: StaffRead, db: DbDep) -> Ticket:
    """A manager gets any ticket; a specialist only tickets they own as guest contact."""
    ticket = await db.get(Ticket, ticket_id)
    if ticket is None or (
        me.role != Role.manager
        and (
            ticket.guest_owner_user_id != me.id
            or ticket.status == TicketStatus.resolved_by_agent  # managers audit these
        )
    ):
        raise HTTPException(status_code=404, detail="Ticket not found")
    return ticket


TicketAccess = Annotated[Ticket, Depends(_ticket_for_staff)]


async def current_guest(request: Request, db: DbDep) -> GuestPrincipal:
    session = await sessions.resolve(db, request.cookies.get(GUEST_COOKIE), SessionKind.guest)
    if session is None or session.reservation_id is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return GuestPrincipal(reservation_id=session.reservation_id)


CurrentGuest = Annotated[GuestPrincipal, Depends(current_guest)]


async def staff_from_ws_cookie(raw: str | None) -> StaffMe | None:
    """Own session per call: the socket re-checks this on every ping cycle."""
    async with SessionLocal() as db:
        return await _staff_from_cookie(db, raw)


async def guest_from_ws_cookie(raw: str | None) -> GuestPrincipal | None:
    async with SessionLocal() as db:
        session = await sessions.resolve(db, raw, SessionKind.guest)
    if session is None or session.reservation_id is None:
        return None
    return GuestPrincipal(reservation_id=session.reservation_id)
