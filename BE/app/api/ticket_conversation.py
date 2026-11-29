"""Staff conversation on a ticket (plan 2.6): the ticket's guest chat, owner, steering and replies.

Every route resolves the chat through the ticket, so a specialist reaches only the chats of
tickets they are the guest contact for (`TicketAccess`).
"""

import uuid
from collections.abc import Awaitable
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.adapters.db.console_repo import load_detail, to_console_message
from app.adapters.db.models import Ticket
from app.auth.deps import DbDep, StaffRead, TicketAccess
from app.domain.chat import ChatMessage
from app.domain.console import (
    ConsoleMessage,
    ConversationDetail,
    HandBackBody,
    HumanMessageBody,
    NudgeBody,
    TakeoverResponse,
)
from app.domain.enums import CLOSED_STATUSES, MessageRole
from app.realtime.hub import Hub
from app.use_cases import calls, copilot, ownership
from app.use_cases.calls import publish_call_change
from app.use_cases.ownership import ConsoleConflict, ConsoleNotFound, OwnershipResult

router = APIRouter(prefix="/api/tickets", tags=["ticket conversation"])


async def _guarded[T](call: Awaitable[T]) -> T:
    try:
        return await call
    except ConsoleConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except ConsoleNotFound:
        raise HTTPException(status_code=404, detail="Conversation not found") from None


def _conversation_id(ticket: Ticket) -> uuid.UUID:
    if ticket.conversation_id is None:
        raise HTTPException(status_code=404, detail="This ticket has no guest conversation")
    return ticket.conversation_id


def _open_conversation_id(ticket: Ticket) -> uuid.UUID:
    """The conversation for a write: a resolved ticket's thread is read-only."""
    conversation_id = _conversation_id(ticket)
    if ticket.status in CLOSED_STATUSES:
        raise HTTPException(status_code=409, detail="This ticket is resolved")
    return conversation_id


def _publish(
    hub: Hub, ticket_id: uuid.UUID, conversation_id: uuid.UUID, event: dict[str, Any]
) -> None:
    hub.publish(f"conversation:{conversation_id}", event)
    hub.publish("board", {"type": "ticket", "ticket_id": str(ticket_id)})


def _owner_response(conversation_id: uuid.UUID, result: OwnershipResult) -> TakeoverResponse:
    conv = result.conversation
    return TakeoverResponse(
        conversation_id=conversation_id,
        owner=conv.owner,
        owner_user_id=conv.owner_user_id,
        owner_name=result.owner_name,
    )


@router.get("/{ticket_id}/conversation", operation_id="getTicketConversation")
async def get_ticket_conversation(
    ticket: TicketAccess, me: StaffRead, db: DbDep
) -> ConversationDetail:
    detail = await load_detail(db, _conversation_id(ticket), me.id)
    if detail is None:
        raise HTTPException(status_code=404, detail="This ticket has no guest conversation")
    return detail


@router.post("/{ticket_id}/takeover", operation_id="takeoverTicket")
async def takeover_ticket(
    ticket: TicketAccess, request: Request, me: StaffRead, db: DbDep
) -> TakeoverResponse:
    ticket_id, conversation_id = ticket.id, _open_conversation_id(ticket)
    result = await _guarded(
        ownership.takeover(db, conversation_id, me, request.app.state.clock.now())
    )
    change = await calls.after_takeover(db, conversation_id, me)
    await db.commit()
    _publish(request.app.state.hub, ticket_id, conversation_id, {"type": "owner"})
    if change is not None:
        publish_call_change(request.app.state.hub, change)
    copilot.on_utterance(request.app, conversation_id)
    return _owner_response(conversation_id, result)


@router.post("/{ticket_id}/hand-back", operation_id="handBackTicket")
async def hand_back_ticket(
    ticket: TicketAccess, body: HandBackBody, request: Request, me: StaffRead, db: DbDep
) -> TakeoverResponse:
    ticket_id, conversation_id = ticket.id, _conversation_id(ticket)
    result = await _guarded(
        ownership.release(db, conversation_id, me, body.note.strip(), request.app.state.clock.now())
    )
    change = await calls.after_handback(db, conversation_id)
    await db.commit()
    _publish(request.app.state.hub, ticket_id, conversation_id, {"type": "owner"})
    if change is not None:
        publish_call_change(request.app.state.hub, change)
    copilot.clear(request.app, conversation_id)
    return _owner_response(conversation_id, result)


@router.post("/{ticket_id}/steer", operation_id="steerAgent")
async def steer_agent(
    ticket: TicketAccess, body: NudgeBody, request: Request, me: StaffRead, db: DbDep
) -> ConsoleMessage:
    ticket_id, conversation_id = ticket.id, _open_conversation_id(ticket)
    result = await _guarded(
        ownership.nudge(db, conversation_id, me, body.text.strip(), request.app.state.clock.now())
    )
    await db.commit()
    _publish(request.app.state.hub, ticket_id, conversation_id, {"type": "message"})
    return to_console_message(result.notes[0])


@router.post("/{ticket_id}/messages", operation_id="sendTicketMessage")
async def send_ticket_message(
    ticket: TicketAccess, body: HumanMessageBody, request: Request, me: StaffRead, db: DbDep
) -> ConsoleMessage:
    app = request.app
    ticket_id, conversation_id = ticket.id, _open_conversation_id(ticket)
    message, _channel = await _guarded(
        ownership.send_human(
            db,
            ticket,
            me,
            body.model_copy(update={"text": body.text.strip()}),
            app.state.clock.now(),
            app.state.playbook.get(),
        )
    )
    await db.commit()
    copilot.on_utterance(app, conversation_id)
    guest_view = ChatMessage(
        id=str(message.id),
        role=MessageRole.human,
        text=message.text,
        at=message.at,
        spoken=(message.llm_meta or {}).get("spoken") is True,
    )
    _publish(
        app.state.hub,
        ticket_id,
        conversation_id,
        {"type": "message", "message": guest_view.model_dump(mode="json")},
    )
    return to_console_message(message)
