"""Read side of the staff console: queue, conversation detail and context (plan 6.1-6.2)."""

import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import (
    Conversation,
    Guest,
    Message,
    Reservation,
    Suggestion,
    Ticket,
    Unit,
    User,
)
from app.domain.attention import AttentionFacts, in_queue, score_attention
from app.domain.console import (
    ConsoleMessage,
    ContextGuest,
    ContextUnit,
    ConversationContext,
    ConversationDetail,
    LinkedTicket,
    QueueItem,
    SuggestionOption,
    SuggestionView,
)
from app.domain.enums import CLOSED_STATUSES, MessageRole, Priority

PRIORITY_ORDER = [Priority.low, Priority.medium, Priority.high, Priority.urgent]


def _channel(message: Message) -> str:
    meta: dict[str, Any] = message.llm_meta or {}
    return "voice" if meta.get("channel") == "voice" else "chat"


def _to_console_message(message: Message) -> ConsoleMessage:
    return ConsoleMessage(
        id=message.id,
        role=message.role.value,
        text=message.text,
        at=message.at,
        channel=_channel(message),  # type: ignore[arg-type]
        private=message.role == MessageRole.system,
    )


def _linked(ticket: Ticket) -> LinkedTicket:
    return LinkedTicket(
        id=ticket.id,
        number=ticket.number,
        title=ticket.title,
        status=ticket.status.value,
        priority=ticket.priority.value,
    )


def _max_priority(tickets: list[Ticket]) -> Priority | None:
    if not tickets:
        return None
    return max((t.priority for t in tickets), key=PRIORITY_ORDER.index)


async def _open_tickets(db: AsyncSession, conversation_ids: list[uuid.UUID]) -> list[Ticket]:
    if not conversation_ids:
        return []
    rows = await db.execute(
        sa.select(Ticket)
        .where(Ticket.conversation_id.in_(conversation_ids))
        .where(Ticket.status.notin_(list(CLOSED_STATUSES)))
        .order_by(Ticket.number)
    )
    return list(rows.scalars().all())


async def _last_messages(
    db: AsyncSession, conversation_ids: list[uuid.UUID]
) -> dict[uuid.UUID, Message]:
    if not conversation_ids:
        return {}
    rows = await db.execute(
        sa.select(Message)
        .where(Message.conversation_id.in_(conversation_ids))
        .where(Message.role != MessageRole.system)
        .distinct(Message.conversation_id)
        .order_by(Message.conversation_id, Message.at.desc(), Message.seq.desc())
    )
    return {m.conversation_id: m for m in rows.scalars().all()}


async def load_queue(db: AsyncSession) -> list[QueueItem]:
    rows = await db.execute(
        sa.select(Conversation, Reservation, Guest.name, Unit.name)
        .join(Reservation, Conversation.reservation_id == Reservation.id)
        .join(Guest, Reservation.guest_id == Guest.id)
        .join(Unit, Reservation.unit_id == Unit.id)
    )
    found = [(c, r, guest, unit) for c, r, guest, unit in rows.all()]
    ids = [c.id for c, *_ in found]
    tickets_by_conv: dict[uuid.UUID, list[Ticket]] = {}
    for ticket in await _open_tickets(db, ids):
        if ticket.conversation_id is not None:
            tickets_by_conv.setdefault(ticket.conversation_id, []).append(ticket)
    last = await _last_messages(db, ids)

    items: list[QueueItem] = []
    for conv, reservation, guest_name, unit_name in found:
        tickets = tickets_by_conv.get(conv.id, [])
        facts = AttentionFacts(
            emergency=any(t.case_type == "emergency" for t in tickets),
            human_owned=conv.owner.value == "human",
            owner_user_id=str(conv.owner_user_id) if conv.owner_user_id else None,
            attention_reason=conv.attention_reason,
            max_open_priority=_max_priority(tickets),
            confidence=conv.agent_confidence,
            frustration=conv.guest_frustration,
            has_open_ticket=bool(tickets),
        )
        if not in_queue(facts):
            continue
        attention = score_attention(facts)
        message = last.get(conv.id)
        items.append(
            QueueItem(
                conversation_id=conv.id,
                reservation_id=reservation.id,
                guest_name=guest_name,
                unit_name=unit_name,
                owner=conv.owner,
                owner_user_id=conv.owner_user_id,
                score=attention.score,
                chips=attention.chips,
                reason=conv.attention_reason,
                last_text=message.text if message else None,
                last_at=message.at if message else None,
                updated_at=conv.updated_at,
            )
        )
    items.sort(key=lambda i: (-i.score, -(i.updated_at.timestamp() if i.updated_at else 0)))
    return items


async def _conversation_base(
    db: AsyncSession, conversation_id: uuid.UUID
) -> tuple[Conversation, Reservation, Guest | None, Unit | None] | None:
    row = (
        await db.execute(
            sa.select(Conversation, Reservation, Guest, Unit)
            .join(Reservation, Conversation.reservation_id == Reservation.id)
            .join(Guest, Reservation.guest_id == Guest.id)
            .join(Unit, Reservation.unit_id == Unit.id)
            .where(Conversation.id == conversation_id)
        )
    ).first()
    if row is None:
        return None
    return row[0], row[1], row[2], row[3]


async def load_detail(
    db: AsyncSession, conversation_id: uuid.UUID, me_id: uuid.UUID
) -> ConversationDetail | None:
    base = await _conversation_base(db, conversation_id)
    if base is None:
        return None
    conv, reservation, guest, unit = base
    tickets = await _open_tickets(db, [conv.id])
    owner = await db.get(User, conv.owner_user_id) if conv.owner_user_id else None
    facts = AttentionFacts(
        emergency=any(t.case_type == "emergency" for t in tickets),
        human_owned=conv.owner.value == "human",
        owner_user_id=str(conv.owner_user_id) if conv.owner_user_id else None,
        attention_reason=conv.attention_reason,
        max_open_priority=_max_priority(tickets),
        confidence=conv.agent_confidence,
        frustration=conv.guest_frustration,
        has_open_ticket=bool(tickets),
    )
    attention = score_attention(facts)
    messages = await db.execute(
        sa.select(Message)
        .where(Message.conversation_id == conv.id)
        .order_by(Message.at, Message.seq)
    )
    suggestion_row = (
        await db.execute(
            sa.select(Suggestion)
            .where(Suggestion.conversation_id == conv.id)
            .order_by(Suggestion.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    suggestion = None
    if suggestion_row is not None and suggestion_row.outcome is None:
        suggestion = SuggestionView(
            id=suggestion_row.id,
            options=[SuggestionOption(**o) for o in suggestion_row.options],
            outcome=suggestion_row.outcome,
            chosen_text=suggestion_row.chosen_text,
        )
    return ConversationDetail(
        conversation_id=conv.id,
        reservation_id=reservation.id,
        guest_name=guest.name if guest else None,
        unit_name=unit.name if unit else None,
        check_in=reservation.check_in,
        check_out=reservation.check_out,
        owner=conv.owner,
        owner_user_id=conv.owner_user_id,
        owner_name=owner.name if owner else None,
        me_owns=conv.owner_user_id == me_id,
        language=conv.language,
        handoff_card=conv.handoff_card,
        score=attention.score,
        chips=attention.chips,
        reason=conv.attention_reason,
        messages=[_to_console_message(m) for m in messages.scalars().all()],
        tickets=[_linked(t) for t in tickets],
        suggestion=suggestion,
    )


async def load_context(db: AsyncSession, conversation_id: uuid.UUID) -> ConversationContext | None:
    base = await _conversation_base(db, conversation_id)
    if base is None:
        return None
    conv, reservation, guest, unit = base
    tickets = await _open_tickets(db, [conv.id])
    return ConversationContext(
        guest=ContextGuest(
            name=guest.name if guest else None,
            email=guest.email if guest else None,
            phone=guest.phone if guest else None,
        ),
        unit=(
            ContextUnit(
                name=unit.name,
                address=unit.address,
                city=unit.city,
                building=unit.building,
                access_notes=unit.access_notes,
            )
            if unit
            else None
        ),
        check_in=reservation.check_in,
        check_out=reservation.check_out,
        tickets=[_linked(t) for t in tickets],
    )
