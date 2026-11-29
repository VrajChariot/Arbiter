from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.domain.calls import GuestCallView
from app.domain.enums import MessageRole

GuestCaseStatus = Literal["open", "in_progress", "waiting", "resolved"]


class ChatMessage(BaseModel):
    id: str
    role: MessageRole
    text: str
    at: datetime
    spoken: bool = False  # the staff reply was spoken on a voice call; the guest UI reads it aloud
    kind: Literal["text", "emergency"] = "text"  # "emergency": the guest UI shows the 112 card


class GuestCaseSummary(BaseModel):
    """Guest-safe view of a case (`UX_GUIDELINES.md` §6.2): never team ids, priority, or tokens."""

    id: str
    ticket_id: str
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


class GuestTicket(BaseModel):
    """One request in the guest's support list; `title` is the guest-facing title."""

    id: str
    number: int
    title: str
    status: GuestCaseStatus
    updated_at: datetime
    last_message: str | None = None


class GuestThread(BaseModel):
    ticket: GuestTicket
    conversation_id: str
    owner: Literal["agent", "human"] = "agent"
    messages: list[ChatMessage]
    cases: list[GuestCaseSummary] = []
    reservation: ReservationInfo
    call: GuestCallView | None = None


class SendMessageBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    channel: Literal["chat", "voice"] = "chat"


class StartRequestBody(SendMessageBody):
    draft_conversation_id: str | None = None


class GuestTurnResult(BaseModel):
    conversation_id: str
    ticket_id: str | None  # None while the request is still an unlisted draft
    merged: bool = False  # the text joined an existing open request
    split_ticket_ids: list[str] = []  # extra requests this message opened
    message: ChatMessage
    reply: ChatMessage | None  # None only when a person owns the conversation
    cases: list[GuestCaseSummary] = []
