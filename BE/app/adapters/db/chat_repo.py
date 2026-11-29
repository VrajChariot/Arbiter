import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import (
    Conversation,
    Guest,
    KnowledgeItem,
    Message,
    Notification,
    Reservation,
    Suggestion,
    Ticket,
    TicketReservation,
    Unit,
)
from app.agent.texts import language_or_default
from app.agent.unit_facts import compact_unit_facts
from app.domain.enums import ConversationOwner, MessageRole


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


async def create_conversation(
    db: AsyncSession, reservation_id: str, language: str, now: datetime
) -> Conversation:
    """A new guest thread. It stays a draft until a ticket binds it."""
    conversation = Conversation(
        id=uuid.uuid4(),
        reservation_id=reservation_id,
        owner=ConversationOwner.agent,
        owner_user_id=None,
        language=language,
        handoff_card=None,
        agent_confidence=None,
        guest_frustration=None,
        attention_reason=None,
        created_at=now,
        updated_at=now,
    )
    db.add(conversation)
    await db.flush()
    return conversation


async def draft_conversation(
    db: AsyncSession, reservation_id: str, conversation_id: uuid.UUID
) -> Conversation | None:
    """A thread of this reservation that no ticket is bound to."""
    return (
        await db.execute(
            sa.select(Conversation)
            .where(Conversation.id == conversation_id)
            .where(Conversation.reservation_id == reservation_id)
            .where(~sa.exists().where(Ticket.conversation_id == Conversation.id))
        )
    ).scalar_one_or_none()


async def ticket_conversation(
    db: AsyncSession,
    ticket_id: uuid.UUID,
    now: datetime,
    *,
    create: bool,
    reservation_id: str | None = None,
) -> Conversation | None:
    """The guest thread bound to a ticket. With `create`, a ticket without one gets a new thread.

    The new thread opens on `reservation_id`, or else on the ticket's first reservation.
    """
    ticket = await db.get(Ticket, ticket_id)
    if ticket is None:
        return None
    if ticket.conversation_id is not None:
        return await db.get(Conversation, ticket.conversation_id)
    if not create:
        return None
    if reservation_id is None:
        reservation_id = (
            await db.execute(
                sa.select(TicketReservation.reservation_id)
                .where(TicketReservation.ticket_id == ticket_id)
                .order_by(TicketReservation.reservation_id)
                .limit(1)
            )
        ).scalar_one_or_none()
    if reservation_id is None:
        return None
    guest_language = (
        await db.execute(
            sa.select(Guest.language)
            .join(Reservation, Reservation.guest_id == Guest.id)
            .where(Reservation.id == reservation_id)
        )
    ).scalar_one()
    conversation = await create_conversation(
        db, reservation_id, language_or_default(guest_language), now
    )
    ticket.conversation_id = conversation.id
    return conversation


async def latest_ticket_conversation(db: AsyncSession, reservation_id: str) -> Conversation | None:
    """The thread of the reservation's most recently updated ticket that has one."""
    return (
        await db.execute(
            sa.select(Conversation)
            .join(Ticket, Ticket.conversation_id == Conversation.id)
            .join(TicketReservation, TicketReservation.ticket_id == Ticket.id)
            .where(TicketReservation.reservation_id == reservation_id)
            .order_by(Ticket.updated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def ticket_in_reservation(
    db: AsyncSession, ticket_id: uuid.UUID, reservation_id: str
) -> Ticket | None:
    """The ticket, if one of its reservations is this one."""
    return (
        await db.execute(
            sa.select(Ticket)
            .join(TicketReservation, TicketReservation.ticket_id == Ticket.id)
            .where(Ticket.id == ticket_id, TicketReservation.reservation_id == reservation_id)
        )
    ).scalar_one_or_none()


async def move_messages(db: AsyncSession, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Moves a draft's messages, suggestions and notifications to a thread, then drops the draft."""
    await db.execute(
        sa.update(Message)
        .where(Message.conversation_id == source_id)
        .values(conversation_id=target_id)
    )
    await db.execute(
        sa.update(Suggestion)
        .where(Suggestion.conversation_id == source_id)
        .values(conversation_id=target_id)
    )
    await db.execute(
        sa.update(Notification)
        .where(Notification.conversation_id == source_id)
        .values(conversation_id=target_id)
    )
    await db.execute(sa.delete(Conversation).where(Conversation.id == source_id))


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
    # A frozen demo clock stamps a guest message with the same `now` the previous agent reply
    # was given +1 ms of: keep the thread in the order the messages were written.
    newest = await db.scalar(
        sa.select(sa.func.max(Message.at)).where(Message.conversation_id == conversation_id)
    )
    if newest is not None and at < newest:
        at = newest + timedelta(milliseconds=1)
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
