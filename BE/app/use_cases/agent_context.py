import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db import chat_repo, knowledge_repo
from app.adapters.db.models import (
    TaskRow,
    Ticket,
    TicketEventRow,
    TicketUnit,
    Unit,
    UnitKnowledge,
    User,
)
from app.agent.prompt import TicketContext
from app.domain.agent_context import AgentContextIn, AgentContextView, LearnIn
from app.domain.enums import FINISHED_TASK_STATUSES, EventActor, TicketEventKind


def should_write_agent_wording(ticket: Ticket) -> bool:
    """The agent may write what/why for a ticket until staff edit its context."""
    return ticket.context_edited_at is None


async def ticket_unit(db: AsyncSession, ticket_id: uuid.UUID) -> Unit | None:
    return (
        await db.execute(
            sa.select(Unit)
            .join(TicketUnit, TicketUnit.unit_id == Unit.id)
            .where(TicketUnit.ticket_id == ticket_id)
            .order_by(Unit.id)
            .limit(1)
        )
    ).scalar_one_or_none()


async def build_ticket_context(db: AsyncSession, ticket: Ticket) -> TicketContext:
    open_tasks = (
        await db.execute(
            sa.select(TaskRow.title)
            .where(TaskRow.ticket_id == ticket.id, TaskRow.status.not_in(FINISHED_TASK_STATUSES))
            .order_by(TaskRow.seq)
        )
    ).scalars()
    return TicketContext(
        number=ticket.number,
        title=ticket.title,
        status=ticket.status.value,
        what=str(ticket.state.get("what", "")),
        why=str(ticket.state.get("why", "")),
        notes=ticket.agent_notes or "",
        open_tasks=list(open_tasks),
    )


def _scope_ids(unit: Unit | None) -> frozenset[str]:
    if unit is None:
        return frozenset()
    return frozenset(x for x in (unit.id, unit.building, unit.city) if x)


async def get_agent_context(db: AsyncSession, ticket: Ticket) -> AgentContextView:
    unit = await ticket_unit(db, ticket.id)
    editor = await db.get(User, ticket.context_edited_by) if ticket.context_edited_by else None
    imported = await chat_repo.knowledge_for_scope(db, _scope_ids(unit))
    learned = await knowledge_repo.unit_knowledge_views(db, unit.id) if unit else []
    return AgentContextView(
        what=str(ticket.state.get("what", "")),
        why=str(ticket.state.get("why", "")),
        notes=ticket.agent_notes or "",
        edited_by_name=editor.name if editor else None,
        edited_at=ticket.context_edited_at,
        unit_id=unit.id if unit else None,
        unit_name=unit.name if unit else None,
        learned=learned,
        imported=[entry.title for entry in imported],
    )


async def update_agent_context(
    db: AsyncSession,
    ticket: Ticket,
    body: AgentContextIn,
    *,
    user_id: uuid.UUID,
    now: datetime,
) -> None:
    before = {
        "what": str(ticket.state.get("what", "")),
        "why": str(ticket.state.get("why", "")),
        "notes": ticket.agent_notes or "",
    }
    ticket.state = {**ticket.state, "what": body.what, "why": body.why}
    ticket.agent_notes = body.notes
    ticket.context_edited_by = user_id
    ticket.context_edited_at = now
    db.add(
        TicketEventRow(
            ticket_id=ticket.id,
            at=now,
            actor=EventActor.human,
            actor_user_id=user_id,
            kind=TicketEventKind.context_edited,
            cause="Agent context edited",
            data={
                "before": before,
                "after": {"what": body.what, "why": body.why, "notes": body.notes},
            },
        )
    )


async def learn_from_reply(
    db: AsyncSession,
    *,
    ticket: Ticket,
    unit_id: str,
    learn: LearnIn,
    user_id: uuid.UUID,
    now: datetime,
) -> UnitKnowledge:
    """Save a staff reply as an answer for the apartment, with an event on the ticket."""
    row = await knowledge_repo.save_learned(
        db,
        unit_id=unit_id,
        question=learn.question,
        answer=learn.answer,
        ticket_id=ticket.id,
        user_id=user_id,
        now=now,
    )
    unit = await db.get(Unit, unit_id)
    unit_name = unit.name if unit else unit_id
    db.add(
        TicketEventRow(
            ticket_id=ticket.id,
            at=now,
            actor=EventActor.human,
            actor_user_id=user_id,
            kind=TicketEventKind.knowledge_learned,
            cause=f"Saved as an answer for {unit_name}",
            data={"unit_id": unit_id, "knowledge_id": str(row.id), "question": learn.question},
        )
    )
    return row
