from datetime import UTC, datetime

from fastapi import Response

from app.config import get_settings

STAFF_COOKIE = "arbiter_staff"
GUEST_COOKIE = "arbiter_guest"


def set_session_cookie(response: Response, name: str, raw: str, expires_at: datetime) -> None:
    response.set_cookie(
        name,
        raw,
        httponly=True,
        samesite="lax",
        secure=get_settings().cookie_secure,
        path="/api",
        expires=expires_at.astimezone(UTC),  # DB tz objects aren't datetime.UTC
    )


def delete_session_cookie(response: Response, name: str) -> None:
    response.delete_cookie(name, path="/api")
