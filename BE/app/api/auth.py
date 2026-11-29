import asyncio

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select

from app.adapters.db.models import User
from app.adapters.vonage.verify import VerifyUnavailable
from app.auth import sessions
from app.auth.challenges import ChallengeStore
from app.auth.cookies import (
    STAFF_COOKIE,
    STAFF_TOKEN_HEADER,
    clear_session,
    issue_session,
    read_staff_token,
)
from app.auth.deps import CurrentStaff, DbDep, to_staff_me
from app.auth.passwords import DUMMY_HASH, verify_password
from app.auth.ratelimit import RateLimited, RateLimiter
from app.domain.auth import LoginRequest, LoginResult, StaffMe
from app.ports.second_factor import SecondFactor

router = APIRouter(prefix="/api/auth", tags=["auth"])

INVALID = "Invalid email or password"
INVALID_CODE = "Invalid or expired code"


class SecondFactorVerify(BaseModel):
    challenge_id: str
    code: str


def _hit(limiter: RateLimiter, key: tuple[str, ...], message: str) -> None:
    try:
        limiter.hit(key)
    except RateLimited as exc:
        raise HTTPException(
            status_code=429,
            detail=message,
            headers={"Retry-After": str(exc.retry_after_s)},
        ) from None


@router.post("/login", operation_id="login")
async def login(body: LoginRequest, request: Request, response: Response, db: DbDep) -> LoginResult:
    email = body.email.strip().lower()
    client_ip = request.client.host if request.client else "unknown"
    _hit(
        request.app.state.login_limiter,
        (client_ip, email),
        "Too many login attempts, try again later",
    )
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
    second_factor: SecondFactor | None = request.app.state.second_factor
    if second_factor is not None and user.phone:
        try:
            provider_id = await second_factor.start(user.phone)
        except VerifyUnavailable:
            raise HTTPException(
                status_code=503, detail="Verification code could not be sent, try again later"
            ) from None
        challenge = request.app.state.challenges.create(user.id, provider_id)
        return LoginResult(status="second_factor_required", challenge_id=challenge.id)
    await sessions.revoke(db, read_staff_token(request))
    raw, expires_at = await sessions.create_staff_session(db, user.id)
    issue_session(
        request,
        response,
        cookie_name=STAFF_COOKIE,
        header_name=STAFF_TOKEN_HEADER,
        raw=raw,
        expires_at=expires_at,
    )
    return LoginResult(status="ok", me=to_staff_me(user))


@router.post("/login/verify", operation_id="loginVerify")
async def login_verify(
    body: SecondFactorVerify, request: Request, response: Response, db: DbDep
) -> LoginResult:
    client_ip = request.client.host if request.client else "unknown"
    _hit(
        request.app.state.login_limiter,
        ("2fa", client_ip, body.challenge_id),
        "Too many login attempts, try again later",
    )
    challenges: ChallengeStore = request.app.state.challenges
    challenge = challenges.get(body.challenge_id)
    if challenge is None:
        raise HTTPException(status_code=401, detail=INVALID_CODE)
    challenge.attempts += 1
    second_factor: SecondFactor | None = request.app.state.second_factor
    if second_factor is None:
        challenges.discard(challenge.id)
        raise HTTPException(status_code=401, detail=INVALID_CODE)
    ok = await second_factor.check(challenge.provider_id, body.code.strip())
    if not ok:
        raise HTTPException(status_code=401, detail=INVALID_CODE)
    challenges.discard(challenge.id)
    user = await db.get(User, challenge.user_id)
    if user is None or not user.password_hash:
        raise HTTPException(status_code=401, detail=INVALID_CODE)
    await sessions.revoke(db, read_staff_token(request))
    raw, expires_at = await sessions.create_staff_session(db, user.id)
    issue_session(
        request,
        response,
        cookie_name=STAFF_COOKIE,
        header_name=STAFF_TOKEN_HEADER,
        raw=raw,
        expires_at=expires_at,
    )
    return LoginResult(status="ok", me=to_staff_me(user))


@router.post("/logout", operation_id="logout", status_code=204)
async def logout(request: Request, response: Response, db: DbDep) -> None:
    await sessions.revoke(db, read_staff_token(request))
    clear_session(request, response, cookie_name=STAFF_COOKIE, header_name=STAFF_TOKEN_HEADER)


@router.get("/me", operation_id="me")
async def me(staff: CurrentStaff) -> StaffMe:
    return staff
