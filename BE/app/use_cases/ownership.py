"""Staff takeover, release, nudge to the agent, and human send on a guest conversation (plan 6.2).

Every function runs inside the caller's transaction and returns what the route must publish.
Private notes (takeover, handback, nudge) are system messages; the agent consumes nudges and
handbacks on its next turn (see `consume_agent_notes`).
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db import chat_repo
from app.adapters.db.models import (
    Conversation,
    Message,
    Suggestion,
    Ticket,
    TicketEventRow,
    User,
)
from app.adapters.db.ticket_store import PostgresTicketStore
from app.domain.auth import StaffMe
from app.domain.console import HumanMessageBody, SuggestionOption
from app.domain.enums import (
    CLOSED_STATUSES,
    ConversationOwner,
    EventActor,
    MessageRole,
    SuggestionOutcome,
    TicketEventKind,
)
from app.domain.events import Analysis, EventKind, NormalizedEvent
from app.domain.playbook import Playbook
from app.domain.reconcile import reconcile
from app.use_cases import agent_context

NOTE_KINDS = ("nudge", "handback")


class ConsoleConflict(Exception):
    """The action does not fit the conversation's current owner (HTTP 409)."""


class ConsoleNotFound(Exception):
    """No such conversation (HTTP 404)."""


@dataclass(frozen=True)
class OwnershipResult:
    conversation: Conversation
    notes: list[Message]  # private system messages written by this action
    owner_name: str | None


async def lock_conversation(db: AsyncSession, conversation_id: uuid.UUID) -> Conversation:
    conversation = (
        await db.execute(
            sa.select(Conversation).where(Conversation.id == conversation_id).with_for_update()
        )
    ).scalar_one_or_none()
    if conversation is None:
        raise ConsoleNotFound
    return conversation


async def _owner_name(db: AsyncSession, conversation: Conversation) -> str | None:
    if conversation.owner_user_id is None:
        return None
    user = await db.get(User, conversation.owner_user_id)
    return user.name if user else None


async def _private_note(
    db: AsyncSession, conversation_id: uuid.UUID, text: str, now: datetime, kind: str
) -> Message:
    return await chat_repo.add_message(
        db,
        conversation_id=conversation_id,
        role=MessageRole.system,
        text=text,
        at=now,
        llm_meta={"kind": kind, "consumed": False},
    )


async def takeover(
    db: AsyncSession, conversation_id: uuid.UUID, me: StaffMe, now: datetime
) -> OwnershipResult:
    conversation = await lock_conversation(db, conversation_id)
    if conversation.owner == ConversationOwner.human and conversation.owner_user_id == me.id:
        return OwnershipResult(conversation, [], me.name)
    if conversation.owner_user_id is not None:
        name = await _owner_name(db, conversation)
        raise ConsoleConflict(f"Already handled by {name or 'a colleague'}")
    conversation.owner = ConversationOwner.human
    conversation.owner_user_id = me.id
    note = await _private_note(db, conversation_id, f"{me.name} took over", now, "takeover")
    return OwnershipResult(conversation, [note], me.name)


async def release(
    db: AsyncSession, conversation_id: uuid.UUID, me: StaffMe, note: str, now: datetime
) -> OwnershipResult:
    conversation = await lock_conversation(db, conversation_id)
    if conversation.owner_user_id != me.id:
        raise ConsoleConflict("Only the owner can hand the conversation back")
    conversation.owner = ConversationOwner.agent
    conversation.owner_user_id = None
    text = f"{me.name} handed back to the agent"
    if note:
        text += f": {note}"
    saved = await _private_note(db, conversation_id, text, now, "handback")
    return OwnershipResult(conversation, [saved], None)


async def nudge(
    db: AsyncSession, conversation_id: uuid.UUID, me: StaffMe, text: str, now: datetime
) -> OwnershipResult:
    conversation = await lock_conversation(db, conversation_id)
    if conversation.owner == ConversationOwner.human and conversation.owner_user_id != me.id:
        name = await _owner_name(db, conversation)
        raise ConsoleConflict(f"Already handled by {name or 'a colleague'}")
    note = await _private_note(db, conversation_id, text, now, "nudge")
    return OwnershipResult(conversation, [note], await _owner_name(db, conversation))


async def consume_agent_notes(db: AsyncSession, conversation_id: uuid.UUID) -> list[str]:
    """Returns unconsumed nudge/handback texts for the agent's next turn and marks them consumed."""
    rows = await db.execute(
        sa.select(Message)
        .where(Message.conversation_id == conversation_id)
        .where(Message.role == MessageRole.system)
        .order_by(Message.at, Message.seq)
    )
    texts: list[str] = []
    for message in rows.scalars().all():
        meta: dict[str, Any] = message.llm_meta or {}
        if meta.get("kind") in NOTE_KINDS and meta.get("consumed") is False:
            texts.append(message.text)
            message.llm_meta = {**meta, "consumed": True}
    return texts


async def _last_guest_channel(db: AsyncSession, conversation_id: uuid.UUID) -> str:
    row = (
        await db.execute(
            sa.select(Message)
            .where(Message.conversation_id == conversation_id)
            .where(Message.role == MessageRole.guest)
            .order_by(Message.at.desc(), Message.seq.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    meta: dict[str, Any] = (row.llm_meta if row else None) or {}
    return "voice" if meta.get("channel") == "voice" else "chat"


async def _record_suggestion_outcome(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    body: HumanMessageBody,
    now: datetime,
    me: StaffMe,
    open_tickets: list[Ticket],
) -> None:
    if body.suggestion_id is None:
        return
    suggestion = await db.get(Suggestion, body.suggestion_id)
    if suggestion is None or suggestion.conversation_id != conversation_id:
        return
    if suggestion.outcome is not None:
        return
    options = [SuggestionOption(**o) for o in suggestion.options]
    accepted = (
        body.option_index is not None
        and body.option_index < len(options)
        and options[body.option_index].text == body.text
    )
    outcome = SuggestionOutcome.accepted if accepted else SuggestionOutcome.edited
    suggestion.outcome = outcome
    suggestion.chosen_text = body.text
    suggestion.outcome_at = now
    for ticket in open_tickets:
        db.add(
            TicketEventRow(
                id=uuid.uuid4(),
                ticket_id=ticket.id,
                at=now,
                actor=EventActor.human,
                actor_user_id=me.id,
                kind=TicketEventKind.suggestion,
                cause=f"Suggestion {outcome.value} by {me.name}",
                data={"suggestion_id": str(suggestion.id), "outcome": outcome.value},
            )
        )


async def send_human(
    db: AsyncSession,
    ticket: Ticket,
    me: StaffMe,
    body: HumanMessageBody,
    now: datetime,
    playbook: Playbook,
) -> tuple[Message, str]:
    """Writes the staff reply, records the suggestion outcome, and reconciles open cases.

    Returns the stored message and the channel it should go out on.
    """
    if ticket.conversation_id is None:
        raise ConsoleNotFound
    conversation_id = ticket.conversation_id
    conversation = await lock_conversation(db, conversation_id)
    if conversation.owner != ConversationOwner.human or conversation.owner_user_id != me.id:
        raise ConsoleConflict("Take over the conversation before replying")
    channel = await _last_guest_channel(db, conversation_id)
    message = await chat_repo.add_message(
        db,
        conversation_id=conversation_id,
        role=MessageRole.human,
        text=body.text,
        at=now,
        llm_meta={"channel": channel, "by": str(me.id)},
    )
    if body.learn is not None:
        unit = await agent_context.ticket_unit(db, ticket.id)
        if unit is None:
            raise ConsoleConflict("This ticket has no apartment to save an answer for")
        await agent_context.learn_from_reply(
            db, ticket=ticket, unit_id=unit.id, learn=body.learn, user_id=me.id, now=now
        )
    open_tickets = [ticket] if ticket.status not in CLOSED_STATUSES else []
    await _record_suggestion_outcome(db, conversation_id, body, now, me, open_tickets)

    store = PostgresTicketStore(db)
    for open_ticket in open_tickets:
        case = await store.get_case(open_ticket.id)
        event = NormalizedEvent(
            at=now,
            kind=EventKind.outbound_message,
            source=me.name,
            text=body.text,
            actor_ref=str(me.id),
            ticket_id=open_ticket.id,
        )
        analysis = Analysis(category="status_update", summary=body.text)
        commands = reconcile(event, analysis, [case] if case else [], playbook, now)
        if commands:
            await store.apply(commands, now, actor=EventActor.human, actor_user_id=me.id)
    return message, channel
