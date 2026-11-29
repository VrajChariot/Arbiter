from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request, Response

from app.auth import sessions
from app.auth.cookies import (
    GUEST_COOKIE,
    GUEST_TOKEN_HEADER,
    clear_session,
    issue_session,
    read_guest_token,
)
from app.auth.deps import CurrentGuest, CurrentStaff, DbDep
from app.config import get_settings
from app.domain.auth import (
    GuestDemoAccount,
    GuestDemoLoginRequest,
    GuestExchangeRequest,
    GuestLinkResult,
    GuestMe,
    Role,
)
from app.use_cases import guest_links

BERLIN = ZoneInfo("Europe/Berlin")

router = APIRouter(tags=["guest-auth"])

LINK_INVALID = "This link is invalid or has expired"


def _require_demo() -> None:
    if not get_settings().demo_mode:
        raise HTTPException(status_code=404)


@router.get("/api/auth/guest/demo-accounts", operation_id="guestDemoAccounts")
async def guest_demo_accounts(request: Request, db: DbDep) -> list[GuestDemoAccount]:
    _require_demo()
    today = request.app.state.clock.now().astimezone(BERLIN).date()
    return await guest_links.demo_accounts(db, today)


@router.post("/api/auth/guest/demo-login", operation_id="guestDemoLogin")
async def guest_demo_login(
    body: GuestDemoLoginRequest, request: Request, response: Response, db: DbDep
) -> GuestMe:
    _require_demo()
    try:
        raw, expires_at = await guest_links.demo_login(
            db, body.reservation_id, request.app.state.clock.now()
        )
    except guest_links.ReservationNotFound:
        raise HTTPException(status_code=404, detail="Reservation not found") from None
    except guest_links.ReservationCancelled:
        raise HTTPException(status_code=409, detail="Reservation is cancelled") from None
    await sessions.revoke(db, read_guest_token(request))
    issue_session(
        request,
        response,
        cookie_name=GUEST_COOKIE,
        header_name=GUEST_TOKEN_HEADER,
        raw=raw,
        expires_at=expires_at,
    )
    return await guest_links.guest_me(db, body.reservation_id)


@router.post("/api/auth/guest/exchange", operation_id="guestExchange")
async def guest_exchange(
    body: GuestExchangeRequest, request: Request, response: Response, db: DbDep
) -> GuestMe:
    try:
        raw, expires_at, reservation_id = await guest_links.exchange_guest_link(db, body.token)
    except guest_links.LinkInvalid:
        raise HTTPException(status_code=401, detail=LINK_INVALID) from None
    # Opening a link on this tab/browser replaces the session it held before.
    await sessions.revoke(db, read_guest_token(request))
    issue_session(
        request,
        response,
        cookie_name=GUEST_COOKIE,
        header_name=GUEST_TOKEN_HEADER,
        raw=raw,
        expires_at=expires_at,
    )
    return await guest_links.guest_me(db, reservation_id)


@router.get("/api/auth/guest/me", operation_id="guestMe")
async def guest_me(guest: CurrentGuest, db: DbDep) -> GuestMe:
    return await guest_links.guest_me(db, guest.reservation_id)


@router.post("/api/auth/guest/logout", operation_id="guestLogout", status_code=204)
async def guest_logout(request: Request, response: Response, db: DbDep) -> None:
    await sessions.revoke(db, read_guest_token(request))
    clear_session(request, response, cookie_name=GUEST_COOKIE, header_name=GUEST_TOKEN_HEADER)


@router.post("/api/reservations/{reservation_id}/guest-link", operation_id="issueGuestLink")
async def issue_guest_link(reservation_id: str, staff: CurrentStaff, db: DbDep) -> GuestLinkResult:
    if staff.role not in (Role.specialist, Role.manager):
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        url = await guest_links.issue_guest_link(db, reservation_id, staff.id)
    except guest_links.ReservationNotFound:
        raise HTTPException(status_code=404, detail="Reservation not found") from None
    except guest_links.ReservationCancelled:
        raise HTTPException(status_code=409, detail="Reservation is cancelled") from None
    return GuestLinkResult(url=url)
