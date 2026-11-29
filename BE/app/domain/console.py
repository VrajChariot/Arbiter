"""Console view models (plan 6.1-6.4). Staff-only DTOs; no ORM types."""

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.domain.agent_context import LearnIn
from app.domain.enums import ConversationOwner


class ConsoleMessage(BaseModel):
    id: uuid.UUID
    role: Literal["guest", "agent", "human", "system"]
    text: str
    at: datetime
    channel: Literal["chat", "voice"] = "chat"
    private: bool = False
    consumed: bool = False


class LinkedTicket(BaseModel):
    id: uuid.UUID
    number: int
    title: str
    status: str
    priority: str


class ContextUnit(BaseModel):
    name: str
    address: str | None
    city: str | None
    building: str | None
    access_notes: str | None


class ContextGuest(BaseModel):
    name: str | None
    email: str | None
    phone: str | None


class ConversationContext(BaseModel):
    guest: ContextGuest
    unit: ContextUnit | None
    check_in: date | None
    check_out: date | None


class ConversationDetail(BaseModel):
    conversation_id: uuid.UUID
    reservation_id: str
    guest_name: str | None
    unit_name: str | None
    check_in: date | None
    check_out: date | None
    owner: ConversationOwner
    owner_user_id: uuid.UUID | None
    owner_name: str | None
    me_owns: bool
    language: str
    handoff_card: dict | None
    score: int
    chips: list[str]
    reason: str | None
    messages: list[ConsoleMessage]
    tickets: list[LinkedTicket]
    stay: ConversationContext


class TakeoverResponse(BaseModel):
    conversation_id: uuid.UUID
    owner: ConversationOwner
    owner_user_id: uuid.UUID | None
    owner_name: str | None


class NudgeBody(BaseModel):
    text: str = Field(min_length=1, max_length=500)


class HandBackBody(BaseModel):
    note: str = Field(default="", max_length=500)


class HumanMessageBody(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    channel: Literal["chat", "voice"] = "chat"
    learn: LearnIn | None = None
