"""Console view models (plan 6.1-6.4). Staff-only DTOs; no ORM types."""

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.domain.enums import ConversationOwner, SuggestionOutcome


class SuggestionOption(BaseModel):
    text: str = Field(min_length=1, max_length=1200)
    chip: str = Field(min_length=1, max_length=40)
    reason: str = Field(default="", max_length=300)


class SuggestionSet(BaseModel):
    """Exactly three reply options drafted for the human owner (plan 6.3)."""

    options: list[SuggestionOption] = Field(min_length=3, max_length=3)


class SuggestionView(BaseModel):
    id: uuid.UUID
    options: list[SuggestionOption]
    outcome: SuggestionOutcome | None = None
    chosen_text: str | None = None


class QueueItem(BaseModel):
    conversation_id: uuid.UUID
    reservation_id: str
    guest_name: str | None
    unit_name: str | None
    owner: ConversationOwner
    owner_user_id: uuid.UUID | None
    score: int
    chips: list[str]
    reason: str | None
    last_text: str | None
    last_at: datetime | None
    updated_at: datetime | None


class QueueResponse(BaseModel):
    items: list[QueueItem]


class ConsoleMessage(BaseModel):
    id: uuid.UUID
    role: Literal["guest", "agent", "human", "system"]
    text: str
    at: datetime
    channel: Literal["chat", "voice"] = "chat"
    private: bool = False


class LinkedTicket(BaseModel):
    id: uuid.UUID
    number: int
    title: str
    status: str
    priority: str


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
    suggestion: SuggestionView | None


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
    tickets: list[LinkedTicket]


class TakeoverResponse(BaseModel):
    conversation_id: uuid.UUID
    owner: ConversationOwner
    owner_user_id: uuid.UUID | None
    owner_name: str | None


class NudgeBody(BaseModel):
    text: str = Field(min_length=1, max_length=500)


class HumanMessageBody(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    suggestion_id: uuid.UUID | None = None
    option_index: int | None = Field(default=None, ge=0, le=2)
