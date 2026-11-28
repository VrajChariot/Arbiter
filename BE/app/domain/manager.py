from datetime import date, datetime

from pydantic import BaseModel, Field, model_validator

from app.domain.enums import OutboundStatus


class UnitOut(BaseModel):
    id: str
    name: str
    address: str | None = None
    city: str | None = None
    building: str | None = None


class UnitReservationOut(BaseModel):
    reservation_id: str
    guest_name: str
    language: str
    check_in: date
    check_out: date
    status: str


class ClosureIn(BaseModel):
    start: date
    end: date
    reason: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def _end_after_start(self) -> "ClosureIn":
        if self.end <= self.start:
            raise ValueError("end must be after start")
        return self


class ClosureOut(BaseModel):
    parent_ticket_id: str
    parent_number: int
    hold_id: str
    child_ticket_ids: list[str]
    outbound_ids: list[str]


class ApproveIn(BaseModel):
    text: str | None = Field(default=None, max_length=2000)


class OutboundOut(BaseModel):
    id: str
    ticket_id: str
    ticket_number: int
    reservation_id: str
    guest_name: str
    unit_name: str
    language: str
    text: str
    status: OutboundStatus
    created_at: datetime
    decided_at: datetime | None = None


class TriageModelStats(BaseModel):
    model: str
    calls: int
    avg_latency_ms: float | None
    fallback_count: int


class MetricsSummary(BaseModel):
    tickets_total: int
    resolved_by_agent_pct: float
    handoffs: int
    suggestion_acceptance_pct: float | None
    avg_tokens_per_ticket: float
    avg_cost_per_ticket_usd: float | None
    agent_turn_p50_latency_ms: float | None
    triage: list[TriageModelStats]
