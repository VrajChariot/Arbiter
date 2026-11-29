import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import Ticket, UnitKnowledge, User
from app.agent.prompt import UnitKnowledgeEntry
from app.domain.agent_context import UnitKnowledgeView

LEARNED_PROMPT_LIMIT = 20


async def learned_for_unit(db: AsyncSession, unit_id: str) -> list[UnitKnowledgeEntry]:
    """Newest learned answers for one apartment, as the agent sees them."""
    rows = (
        await db.execute(
            sa.select(UnitKnowledge)
            .where(UnitKnowledge.unit_id == unit_id)
            .order_by(UnitKnowledge.created_at.desc())
            .limit(LEARNED_PROMPT_LIMIT)
        )
    ).scalars()
    return [UnitKnowledgeEntry(question=r.question, answer=r.answer) for r in rows]


async def save_learned(
    db: AsyncSession,
    *,
    unit_id: str,
    question: str,
    answer: str,
    ticket_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
    now: datetime,
) -> UnitKnowledge:
    row = UnitKnowledge(
        unit_id=unit_id,
        question=question,
        answer=answer,
        source_ticket_id=ticket_id,
        answered_by_user_id=user_id,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    await db.flush()
    return row


async def get_learned(db: AsyncSession, knowledge_id: uuid.UUID) -> UnitKnowledge | None:
    return await db.get(UnitKnowledge, knowledge_id)


def update_learned(
    row: UnitKnowledge,
    *,
    question: str,
    answer: str,
    user_id: uuid.UUID,
    now: datetime,
) -> None:
    row.question = question
    row.answer = answer
    row.updated_at = now
    row.updated_by_user_id = user_id


async def delete_learned(db: AsyncSession, row: UnitKnowledge) -> None:
    await db.delete(row)


def _views_query(*conditions: sa.ColumnElement[bool]) -> sa.Select:
    return (
        sa.select(UnitKnowledge, User.name, Ticket.number)
        .outerjoin(User, User.id == UnitKnowledge.answered_by_user_id)
        .outerjoin(Ticket, Ticket.id == UnitKnowledge.source_ticket_id)
        .where(*conditions)
        .order_by(UnitKnowledge.created_at.desc())
    )


def _view(row: sa.Row) -> UnitKnowledgeView:
    entry, answered_by_name, ticket_number = row
    return UnitKnowledgeView(
        id=str(entry.id),
        question=entry.question,
        answer=entry.answer,
        answered_by_name=answered_by_name,
        source_ticket_number=ticket_number,
        created_at=entry.created_at,
        updated_at=entry.updated_at,
    )


async def unit_knowledge_views(db: AsyncSession, unit_id: str) -> list[UnitKnowledgeView]:
    rows = (await db.execute(_views_query(UnitKnowledge.unit_id == unit_id))).all()
    return [_view(r) for r in rows]


async def knowledge_view(db: AsyncSession, knowledge_id: uuid.UUID) -> UnitKnowledgeView | None:
    row = (await db.execute(_views_query(UnitKnowledge.id == knowledge_id))).first()
    return None if row is None else _view(row)
