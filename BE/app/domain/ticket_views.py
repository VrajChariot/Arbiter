from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

from app.agent.decision import HandoffCard
from app.domain.enums import (
    EventActor,
    HoldKind,
    HoldStatus,
    Priority,
    TaskKind,
    TaskStatus,
    TicketEventKind,
    TicketStatus,
)


class TaskCounts(BaseModel):
    open: int
    done: int


class TicketIssueView(BaseModel):
    """A failure-mode flag on a case, as the board shows it (code plus the text in the case)."""

    code: str
    message: str


class TicketSummary(BaseModel):
    id: str
    number: int
    title: str
    status: TicketStatus
    priority: Priority
    team: str
    owner_line: str
    unit_names: list[str]
    guest_names: list[str]
    task_counts: TaskCounts
    updated_at: datetime
    unit_held: bool = False
    lead_assignee_id: str | None = None  # assignee of the task that answers 'who fixes it'
    issues: list[TicketIssueView] = []  # check flags recorded on the case
    overdue: bool = False  # an open task is past its due time
    guest_owner_id: str | None = None  # guest-communication specialist who owns the ticket
    guest_owner_name: str | None = None
    unit_ids: list[str] = []
    attention: str | None = None  # why the chat needs a person, from its conversation
    chat_owner: Literal["agent", "human"] | None = None
    chat_owner_name: str | None = None
    guest_title: str | None = None  # what the guest sees as the title, when it differs


class TaskView(BaseModel):
    id: str
    seq: int
    team: str
    kind: TaskKind
    title: str
    status: TaskStatus
    assignee_name: str | None
    due_at: datetime | None
    waiting_on: str | None
    blocks_closure: bool
    last_note: str | None = None  # newest note a person or the technician left on this task


class EventView(BaseModel):
    at: datetime
    kind: TicketEventKind
    actor: EventActor
    cause: str
    data: dict[str, Any]


class LlmUsage(BaseModel):
    calls: int
    input_tokens: int
    output_tokens: int
    latency_ms_total: int
    cost_usd: float | None


class UnitHoldView(BaseModel):
    id: str
    unit_id: str
    kind: HoldKind
    reason: str
    status: HoldStatus
    placed_at: datetime
    release_proposed_at: datetime | None
    released_at: datetime | None
    release_note: str | None


class AssignmentView(BaseModel):
    team: str
    team_name: str
    team_reason: str  # why the case went to this team, in playbook terms
    guest_owner_name: str | None = None
    guest_owner_reason: str | None = None  # cause of the guest-contact assignment event


class ChildTicketView(BaseModel):
    id: str
    number: int
    title: str
    status: TicketStatus


class StaffLoad(BaseModel):
    user_id: str
    name: str
    open_tickets: int


class TicketDetail(TicketSummary):
    summary: str
    what: str
    why: str
    resolution_note: str | None
    handoff_card: HandoffCard | None = None
    tasks: list[TaskView]
    events: list[EventView]
    unit_holds: list[UnitHoldView]
    llm: LlmUsage
    assignment: AssignmentView
    parent_id: str | None = None
    parent_number: int | None = None
    children: list[ChildTicketView] = []
    conversation_id: str | None = None  # the guest thread bound to this ticket, if any
