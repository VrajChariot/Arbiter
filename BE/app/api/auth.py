import asyncio

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import select

from app.adapters.db.models import User
from app.auth import sessions
from app.auth.cookies import STAFF_COOKIE, delete_session_cookie, set_session_cookie
from app.auth.deps import CurrentStaff, DbDep, to_staff_me
from app.auth.passwords import DUMMY_HASH, verify_password
from app.auth.ratelimit import RateLimited
from app.domain.auth import LoginRequest, LoginResult, StaffMe

router = APIRouter(prefix="/api/auth", tags=["auth"])

INVALID = "Invalid email or password"


@router.post("/login", operation_id="login")
async def login(body: LoginRequest, request: Request, response: Response, db: DbDep) -> LoginResult:
    email = body.email.strip().lower()
    client_ip = request.client.host if request.client else "unknown"
    try:
        request.app.state.login_limiter.hit((client_ip, email))
    except RateLimited as exc:
        raise HTTPException(
            status_code=429,
            detail="Too many login attempts, try again later",
            headers={"Retry-After": str(exc.retry_after_s)},
        ) from None
    user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
    # Always verify once so unknown and field users cost the same as a wrong password.
    # argon2 is CPU-bound: keep it off the event loop that serves the sockets.
    ok = await asyncio.to_thread(
        verify_password,
        body.password,
        user.password_hash if user and user.password_hash else DUMMY_HASH,
    )
    if user is None or not user.password_hash or not ok:
        raise HTTPException(status_code=401, detail=INVALID)
    await sessions.revoke(db, request.cookies.get(STAFF_COOKIE))
    raw, expires_at = await sessions.create_staff_session(db, user.id)
    set_session_cookie(response, STAFF_COOKIE, raw, expires_at)
    return LoginResult(status="ok", me=to_staff_me(user))


@router.post("/logout", operation_id="logout", status_code=204)
async def logout(request: Request, response: Response, db: DbDep) -> None:
    await sessions.revoke(db, request.cookies.get(STAFF_COOKIE))
    delete_session_cookie(response, STAFF_COOKIE)


@router.get("/me", operation_id="me")
async def me(staff: CurrentStaff) -> StaffMe:
    return staff
