from datetime import datetime

from pydantic import BaseModel, Field


class AgentContextIn(BaseModel):
    what: str = Field(default="", max_length=500)
    why: str = Field(default="", max_length=500)
    notes: str = Field(default="", max_length=2000)


class LearnIn(BaseModel):
    """A question and its answer for one apartment (also the body for editing a learned entry)."""

    question: str = Field(min_length=1, max_length=300)
    answer: str = Field(min_length=1, max_length=1000)


class UnitKnowledgeView(BaseModel):
    id: str
    question: str
    answer: str
    answered_by_name: str | None
    source_ticket_number: int | None
    created_at: datetime
    updated_at: datetime


class AgentContextView(BaseModel):
    what: str
    why: str
    notes: str
    edited_by_name: str | None
    edited_at: datetime | None
    unit_id: str | None
    unit_name: str | None
    learned: list[UnitKnowledgeView]
    imported: list[str]
