import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import (
    Conversation,
    Guest,
    KnowledgeItem,
    Message,
    Reservation,
    Unit,
)
from app.agent.texts import language_or_default
from app.agent.unit_facts import compact_unit_facts
from app.domain.enums import MessageRole


@dataclass(frozen=True)
class ReservationContext:
    reservation_id: str
    unit_id: str
    unit_name: str
    guest_first_name: str
    language: str
    scope_ids: frozenset[str]  # unit, building, property and city ids of the unit
    unit_facts: str = ""


@dataclass(frozen=True)
class KnowledgeEntry:
    id: str
    title: str
    body: str
    tags: list[str] = field(default_factory=list)


async def reservation_context(db: AsyncSession, reservation_id: str) -> ReservationContext:
    row = (
        await db.execute(
            sa.select(Reservation, Guest, Unit)
            .join(Guest, Guest.id == Reservation.guest_id)
            .join(Unit, Unit.id == Reservation.unit_id)
            .where(Reservation.id == reservation_id)
        )
    ).one()
    reservation, guest, unit = row
    scope: set[str] = {unit.id}
    for layer in ("unit", "building", "property", "city"):
        node = (unit.raw or {}).get(layer) or {}
        if node.get("resourceId"):
            scope.add(node["resourceId"])
    unit_facts = compact_unit_facts(
        unit_name=unit.name,
        address=unit.address,
        city=unit.city,
        check_in=reservation.check_in,
        check_out=reservation.check_out,
        unit_raw=unit.raw,
    )
    return ReservationContext(
        reservation_id=reservation.id,
        unit_id=unit.id,
        unit_name=unit.name,
        guest_first_name=guest.name.split()[0] if guest.name.strip() else "",
        language=language_or_default(guest.language),
        scope_ids=frozenset(scope),
        unit_facts=unit_facts,
    )


async def ensure_conversation(
    db: AsyncSession, reservation_id: str, language: str, now: datetime
) -> Conversation:
    """One conversation per reservation. Race-safe: the insert is ignored if it already exists."""
    await db.execute(
        insert(Conversation)
        .values(
            id=uuid.uuid4(),
            reservation_id=reservation_id,
            language=language,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_nothing(index_elements=["reservation_id"])
    )
    conversation = (
        await db.execute(
            sa.select(Conversation).where(Conversation.reservation_id == reservation_id)
        )
    ).scalar_one()
    return conversation


async def list_messages(
    db: AsyncSession, conversation_id: uuid.UUID, *, include_private: bool = False
) -> list[Message]:
    query = sa.select(Message).where(Message.conversation_id == conversation_id)
    if not include_private:
        query = query.where(Message.role != MessageRole.system)
    rows = await db.execute(query.order_by(Message.at, Message.seq))
    return list(rows.scalars().all())


async def recent_messages(
    db: AsyncSession, conversation_id: uuid.UUID, limit: int = 12, *, include_private: bool = False
) -> list[Message]:
    query = sa.select(Message).where(Message.conversation_id == conversation_id)
    if not include_private:
        query = query.where(Message.role != MessageRole.system)
    rows = await db.execute(query.order_by(Message.at.desc(), Message.seq.desc()).limit(limit))
    return list(reversed(rows.scalars().all()))


async def add_message(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    role: MessageRole,
    text: str,
    at: datetime,
    llm_meta: dict[str, Any] | None = None,
) -> Message:
    message = Message(
        id=uuid.uuid4(),
        conversation_id=conversation_id,
        role=role,
        text=text,
        at=at,
        llm_meta=llm_meta,
    )
    db.add(message)
    await db.flush()
    return message


async def knowledge_for_scope(db: AsyncSession, scope_ids: frozenset[str]) -> list[KnowledgeEntry]:
    """Knowledge linked to any id in scope (unit, building, property or city)."""
    items = (await db.execute(sa.select(KnowledgeItem).order_by(KnowledgeItem.id))).scalars()
    entries: list[KnowledgeEntry] = []
    for item in items:
        linked = {link.get("resourceId") for link in (item.links or [])}
        if linked & scope_ids:
            entries.append(
                KnowledgeEntry(id=item.id, title=item.title, body=item.body, tags=item.tags or [])
            )
    return entries
