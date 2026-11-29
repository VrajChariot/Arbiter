from datetime import UTC, datetime

from fastapi import Request, Response

from app.config import get_settings

STAFF_COOKIE = "arbiter_staff"
GUEST_COOKIE = "arbiter_guest"
TAB_SESSION_HEADER = "x-tab-session"
STAFF_TOKEN_HEADER = "x-staff-token"
GUEST_TOKEN_HEADER = "x-guest-token"


def is_tab_session(request: Request) -> bool:
    """Browser tabs opt into per-tab tokens so multiple accounts can share one browser."""
    return request.headers.get(TAB_SESSION_HEADER) == "1"


def read_staff_token(request: Request) -> str | None:
    if is_tab_session(request):
        return request.headers.get(STAFF_TOKEN_HEADER) or None
    return request.headers.get(STAFF_TOKEN_HEADER) or request.cookies.get(STAFF_COOKIE)


def read_guest_token(request: Request) -> str | None:
    if is_tab_session(request):
        return request.headers.get(GUEST_TOKEN_HEADER) or None
    return request.headers.get(GUEST_TOKEN_HEADER) or request.cookies.get(GUEST_COOKIE)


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


def issue_session(
    request: Request,
    response: Response,
    *,
    cookie_name: str,
    header_name: str,
    raw: str,
    expires_at: datetime,
) -> None:
    if is_tab_session(request):
        response.headers[header_name] = raw
        delete_session_cookie(response, cookie_name)
    else:
        set_session_cookie(response, cookie_name, raw, expires_at)


def clear_session(
    request: Request,
    response: Response,
    *,
    cookie_name: str,
    header_name: str,
) -> None:
    if is_tab_session(request):
        response.headers[header_name] = ""
        delete_session_cookie(response, cookie_name)
    else:
        delete_session_cookie(response, cookie_name)
