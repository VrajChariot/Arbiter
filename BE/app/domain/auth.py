from datetime import date
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class Role(StrEnum):
    specialist = "specialist"
    manager = "manager"
    field = "field"


class StaffMe(BaseModel):
    id: UUID
    email: str
    name: str
    role: Role
    team: str | None = None


class LoginRequest(BaseModel):
    email: str
    password: str


class LoginResult(BaseModel):
    status: Literal["ok", "second_factor_required"]
    me: StaffMe | None = None
    challenge_id: str | None = None


class GuestPrincipal(BaseModel):
    reservation_id: str


class GuestMe(BaseModel):
    reservation_id: str
    guest_name: str
    unit_name: str
    language: str
    check_in: date
    check_out: date


class GuestDemoAccount(BaseModel):
    reservation_id: str
    guest_name: str
    unit_name: str
    check_in: date
    check_out: date
    stay: Literal["in_house", "upcoming", "past"]
    language: str  # the guest's language code, shown in the demo picker


class GuestDemoLoginRequest(BaseModel):
    reservation_id: str


class GuestBooking(BaseModel):
    reservation_id: str
    guest_first_name: str
    unit_name: str
    address: str
    city: str
    check_in: date
    check_out: date
    nights: int
    guests: int
    language: str


class GuestExchangeRequest(BaseModel):
    token: str


class GuestLinkResult(BaseModel):
    url: str
