"""Reply suggestions for a human owner (plan 6.3).

Runs in the background after a guest writes into a human-owned conversation. The DB transaction is
not held open across the LLM call: context is read, the LLM is called, the result is stored.
"""

import logging
import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.adapters.db import chat_repo
from app.adapters.db.models import Conversation, Guest, Reservation, Suggestion, Ticket, Unit
from app.agent.unit_facts import compact_unit_facts
from app.domain.console import SuggestionOption, SuggestionSet
from app.domain.enums import (
    CLOSED_STATUSES,
    ConversationOwner,
    MessageRole,
    SuggestionOutcome,
)
from app.domain.playbook import Playbook
from app.ports.llm import LLM
from app.realtime.hub import Hub

log = logging.getLogger(__name__)

SYSTEM = (
    "You draft exactly three short reply options for a hotel staff member answering a guest. "
    "Write each option in the conversation's language. Use only the facts given. Never state "
    "amounts of money. Options differ in approach (for example: confirm and act, ask one question, "
    "give a time estimate). Each option has a chip (2-3 words) and a one-line reason."
)


def _role(message_role: MessageRole) -> str:
    return "Guest" if message_role == MessageRole.guest else "Agent/staff"


async def _context_prompt(db: AsyncSession, conversation: Conversation, playbook: Playbook) -> str:
    row = (
        await db.execute(
            sa.select(Reservation, Guest.name, Unit)
            .join(Guest, Reservation.guest_id == Guest.id)
            .join(Unit, Reservation.unit_id == Unit.id)
            .where(Reservation.id == conversation.reservation_id)
        )
    ).first()
    reservation, guest_name, unit = row if row else (None, None, None)
    tickets = list(
        (
            await db.execute(
                sa.select(Ticket)
                .where(Ticket.conversation_id == conversation.id)
                .where(Ticket.status.notin_(list(CLOSED_STATUSES)))
                .order_by(Ticket.number)
            )
        )
        .scalars()
        .all()
    )
    lines: list[str] = [f"Conversation language: {conversation.language}"]
    if reservation is not None and unit is not None:
        lines.append(
            compact_unit_facts(
                unit_name=unit.name,
                address=unit.address,
                city=unit.city,
                check_in=reservation.check_in,
                check_out=reservation.check_out,
                unit_raw=unit.raw,
            )
        )
    lines.append(f"Guest name: {guest_name or 'unknown'}")
    if tickets:
        lines.append("Open cases:")
        for ticket in tickets:
            lines.append(
                f"- ARB-{ticket.number} [{ticket.priority.value}] {ticket.title} "
                f"(status {ticket.status.value})"
            )
            case_type = playbook.case(ticket.case_type) if ticket.case_type else None
            if case_type is not None and case_type.steps:
                lines.append("  Playbook steps: " + "; ".join(case_type.steps))
    lines.append("Recent messages:")
    for message in await chat_repo.recent_messages(db, conversation.id, limit=12):
        if message.role == MessageRole.system:
            continue
        lines.append(f"{_role(message.role)}: {message.text}")
    lines.append("Write three reply options for the staff member to send to the guest.")
    return "\n".join(lines)


async def precompute_suggestions(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    llm: LLM,
    playbook: Playbook,
    hub: Hub,
    conversation_id: uuid.UUID,
    now: datetime,
) -> None:
    async with session_factory() as db:
        conversation = await db.get(Conversation, conversation_id)
        if conversation is None or conversation.owner != ConversationOwner.human:
            return
        await db.execute(
            sa.update(Suggestion)
            .where(Suggestion.conversation_id == conversation_id)
            .where(Suggestion.outcome.is_(None))
            .values(outcome=SuggestionOutcome.ignored, outcome_at=now)
        )
        prompt = await _context_prompt(db, conversation, playbook)
        await db.commit()

    try:
        result = await llm.generate_json(
            tier="lite", system=SYSTEM, prompt=prompt, schema=SuggestionSet, timeout_s=15
        )
    except Exception:  # the ticket page simply shows no suggestions; staff can still write
        log.warning("suggestions failed for conversation %s", conversation_id, exc_info=True)
        return
    options: list[SuggestionOption] = result.value.options

    async with session_factory() as db:
        suggestion_id = uuid.uuid4()
        db.add(
            Suggestion(
                id=suggestion_id,
                conversation_id=conversation_id,
                options=[o.model_dump() for o in options],
                created_at=now,
            )
        )
        await db.commit()
    hub.publish(
        f"conversation:{conversation_id}",
        {
            "type": "suggestions.ready",
            "conversation_id": str(conversation_id),
            "suggestion": {
                "id": str(suggestion_id),
                "options": [o.model_dump() for o in options],
                "outcome": None,
                "chosen_text": None,
            },
        },
    )
