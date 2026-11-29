import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.domain.enums import CallState


class GuestCallView(BaseModel):
    """The guest's view of their live call: state only, plus the claimer's first name once human."""

    id: str
    state: CallState
    person_name: str | None = None


class RingingCall(BaseModel):
    """One call ringing a staff member's console (plan 7.2 B2)."""

    call_id: str
    ticket_id: str
    ticket_number: int
    guest_name: str
    unit_name: str
    language: str
    reason: str
    problem: str | None
    tried: str | None
    says_now: str | None
    needs_human_at: datetime
    emergency: bool


class ClaimCallResult(BaseModel):
    ticket_id: str
    conversation_id: str


class StaffCallView(BaseModel):
    """The staff view of a call: state, who holds it, and whether the summary is stored."""

    call_id: str
    ticket_id: str
    conversation_id: str
    state: CallState
    claimed_by_id: str | None = None
    claimed_by_name: str | None = None
    started_at: datetime
    claimed_at: datetime | None = None
    ended_at: datetime | None = None
    summary_ready: bool = False


class WidgetAction(BaseModel):
    """A one-click action a copilot widget offers; `id` is a server allowlist key."""

    id: Literal["ping_team", "create_task"]
    label: str
    team: str
    title: str | None = None


class Widget(BaseModel):
    """One live copilot suggestion, private to the specialist."""

    id: str
    kind: Literal["say_this", "fact", "heads_up", "action"]
    title: str
    body: str
    reason: str
    source: str
    action: WidgetAction | None = None


class AppliedAction(BaseModel):
    """A copilot widget the specialist acted on; stored as a ticket event so reloads keep it."""

    id: str
    label: str
    outcome: Literal["said", "sent", "applied"]
    result: str | None = None
    at: datetime
    by_name: str | None = None


class CopilotState(BaseModel):
    """What the specialist's copilot shows now: the current widgets and what was done from them."""

    widgets: list[Widget] = Field(default_factory=list)
    applied: list[AppliedAction] = Field(default_factory=list)


class ResolveWidgetBody(BaseModel):
    """How the specialist closed a widget; `dismissed` only removes it."""

    outcome: Literal["said", "sent", "dismissed"]


class FollowUp(BaseModel):
    """A follow-up team the call summary proposes; `pinged` and `task_id` record what ran."""

    team: str
    reason: str
    needs_call: bool
    pinged: bool = False
    task_id: str | None = None


class CallTranscriptLine(BaseModel):
    role: str
    text: str
    at: datetime
    by_name: str | None = None


class CallSummary(BaseModel):
    """The stored post-call summary; `summary` is None while generation is pending."""

    call_id: str
    state: CallState
    summary: str | None = None
    outcome: str | None = None
    follow_ups: list[FollowUp] = Field(default_factory=list)
    transcript: list[CallTranscriptLine] = Field(default_factory=list)


class RtcSignal(BaseModel):
    """One WebRTC signalling step relayed between the specialist and the guest browser."""

    kind: Literal["offer", "answer", "ice", "bye"]
    payload: dict[str, Any] = Field(default_factory=dict)


class StaffVoiceTokenBody(BaseModel):
    """Asks for the specialist's speech-to-text token on a call they hold."""

    call_id: uuid.UUID
