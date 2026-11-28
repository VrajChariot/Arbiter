"""Signed, expiring per-assignment links for field staff (no login). GET never mutates."""

import uuid
from dataclasses import dataclass

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.config import get_settings

SALT = "arbiter-field-task"
MAX_AGE_S = 7 * 24 * 3600


class FieldLinkInvalid(Exception):
    pass


class FieldLinkExpired(Exception):
    pass


@dataclass(frozen=True)
class FieldClaims:
    ticket_id: uuid.UUID
    user_id: uuid.UUID


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().session_secret, salt=SALT)


def sign_field_link(ticket_id: uuid.UUID, user_id: uuid.UUID) -> str:
    return _serializer().dumps({"t": str(ticket_id), "u": str(user_id)})


def verify_field_link(token: str, max_age_s: int = MAX_AGE_S) -> FieldClaims:
    try:
        data = _serializer().loads(token, max_age=max_age_s)
        return FieldClaims(ticket_id=uuid.UUID(data["t"]), user_id=uuid.UUID(data["u"]))
    except SignatureExpired:
        raise FieldLinkExpired from None
    except (BadSignature, KeyError, ValueError, TypeError):
        raise FieldLinkInvalid from None
