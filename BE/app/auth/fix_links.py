"""Signed, expiring links for the property manager who confirms a unit fix (no login).

Mirrors `field_links`. GET never mutates.
"""

import uuid
from dataclasses import dataclass

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.config import get_settings

SALT = "arbiter-fix-confirm"
MAX_AGE_S = 14 * 24 * 3600


class FixLinkInvalid(Exception):
    pass


class FixLinkExpired(Exception):
    pass


@dataclass(frozen=True)
class FixClaims:
    hold_id: uuid.UUID
    user_id: uuid.UUID


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().session_secret, salt=SALT)


def sign_fix_link(hold_id: uuid.UUID, user_id: uuid.UUID) -> str:
    return _serializer().dumps({"h": str(hold_id), "u": str(user_id)})


def verify_fix_link(token: str, max_age_s: int = MAX_AGE_S) -> FixClaims:
    try:
        data = _serializer().loads(token, max_age=max_age_s)
        return FixClaims(hold_id=uuid.UUID(data["h"]), user_id=uuid.UUID(data["u"]))
    except SignatureExpired:
        raise FixLinkExpired from None
    except (BadSignature, KeyError, ValueError, TypeError):
        raise FixLinkInvalid from None
