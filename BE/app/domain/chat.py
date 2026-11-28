from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.domain.enums import MessageRole


class ChatMessage(BaseModel):
    id: str
    role: MessageRole
    text: str
    at: datetime
    kind: Literal["text", "emergency"] = "text"  # "emergency": the guest UI shows the 112 card


class ReservationInfo(BaseModel):
    unit_name: str
    guest_first_name: str
    language: str


class GuestConversation(BaseModel):
    conversation_id: str
    messages: list[ChatMessage]
    reservation: ReservationInfo


class SendMessageBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class SendMessageResult(BaseModel):
    message: ChatMessage
    reply: ChatMessage | None  # None only when a person owns the conversation
