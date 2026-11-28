from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.domain.enums import MessageRole

GuestCaseStatus = Literal["open", "in_progress", "waiting", "resolved"]


class ChatMessage(BaseModel):
    id: str
    role: MessageRole
    text: str
    at: datetime
    kind: Literal["text", "emergency"] = "text"  # "emergency": the guest UI shows the 112 card


class GuestCaseSummary(BaseModel):
    """Guest-safe view of a case (`UX_GUIDELINES.md` §6.2): never team ids, priority, or tokens."""

    id: str
    number: int
    what: str
    next_step: str
    status: GuestCaseStatus
    anchor_message_id: str | None = None
    updated_at: datetime
    update_count: int = 1


class ReservationInfo(BaseModel):
    unit_name: str
    guest_first_name: str
    language: str


class GuestConversation(BaseModel):
    conversation_id: str
    owner: Literal["agent", "human"] = "agent"
    messages: list[ChatMessage]
    cases: list[GuestCaseSummary] = []
    reservation: ReservationInfo


class SendMessageBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    channel: Literal["chat", "voice"] = "chat"


class SendMessageResult(BaseModel):
    message: ChatMessage
    reply: ChatMessage | None  # None only when a person owns the conversation
    cases: list[GuestCaseSummary] = []
