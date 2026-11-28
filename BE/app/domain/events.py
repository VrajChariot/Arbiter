"""Everything that can happen to a case, normalised, plus the triage result that describes it."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

from app.domain.enums import Priority, TaskStatus


class EventKind(StrEnum):
    guest_message = "guest_message"
    outbound_message = "outbound_message"  # Arbiter or staff wrote to the guest
    partner_update = "partner_update"
    technician_note = "technician_note"
    owner_email = "owner_email"
    phone_call = "phone_call"
    device_event = "device_event"
    booking_event = "booking_event"
    cleaning_event = "cleaning_event"
    outside_world = "outside_world"
    automation = "automation"
    review = "review"


# Events written by a person or company working a task: they update tasks, they never open cases.
PARTNER_KINDS = frozenset(
    {
        EventKind.partner_update,
        EventKind.technician_note,
        EventKind.owner_email,
        EventKind.phone_call,
    }
)


class NormalizedEvent(BaseModel):
    at: datetime
    kind: EventKind
    source: str  # free text: "guest", "Haustechnik Kowalczyk", "system"
    text: str = ""
    actor_ref: str | None = None  # people id (sender resolved by lookup, no LLM)
    actor_team: str | None = None  # playbook team of the sender, if known
    reservation_id: str | None = None
    unit_id: str | None = None
    ticket_id: uuid.UUID | None = None  # known from the link or the subject line


Category = Literal[
    "question",
    "new_issue",
    "status_update",
    "resolution_signal",
    "needs_human",
    "emergency",
    "noise",
]


class PriorityOverride(BaseModel):
    priority: Priority
    reason: str


class Analysis(BaseModel):
    """What triage (Decision 1, Flash or the agent turn) concluded. Pure data for the reconciler."""

    category: Category
    case_type_id: str | None = None
    ticket_number: int | None = None  # the candidate case this belongs to, if any
    resolved: bool = False
    problem_persists: bool = False  # "still no hot water" after a fix was reported
    summary: str = ""
    priority_override: PriorityOverride | None = None
    task_status: TaskStatus | None = None  # what a partner update says about the task
    waiting_on: str | None = None
    due_at: datetime | None = None
    affected_unit_ids: list[str] = []
