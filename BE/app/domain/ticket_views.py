from datetime import datetime
from typing import Any

from pydantic import BaseModel

from app.agent.decision import HandoffCard
from app.domain.enums import (
    EventActor,
    Priority,
    TaskKind,
    TaskStatus,
    TicketEventKind,
    TicketStatus,
)


class TaskCounts(BaseModel):
    open: int
    done: int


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


class TicketDetail(TicketSummary):
    summary: str
    what: str
    why: str
    resolution_note: str | None
    handoff_card: HandoffCard | None = None
    tasks: list[TaskView]
    events: list[EventView]
    llm: LlmUsage
