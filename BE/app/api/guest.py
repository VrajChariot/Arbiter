from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request

from app.adapters.db import chat_repo
from app.adapters.db.models import Message
from app.auth.deps import CurrentGuest, DbDep
from app.auth.ratelimit import RateLimited
from app.domain.chat import (
    ChatMessage,
    GuestConversation,
    ReservationInfo,
    SendMessageBody,
    SendMessageResult,
)
from app.use_cases.handle_guest_message import handle_guest_message

router = APIRouter(prefix="/api/guest", tags=["guest"])


def _chat_message(message: Message) -> ChatMessage:
    kind = "emergency" if (message.llm_meta or {}).get("kind") == "emergency" else "text"
    return ChatMessage(
        id=str(message.id), role=message.role, text=message.text, at=message.at, kind=kind
    )


@router.get("/conversation", operation_id="guestConversation")
async def guest_conversation(guest: CurrentGuest, db: DbDep) -> GuestConversation:
    now = datetime.now(UTC)
    ctx = await chat_repo.reservation_context(db, guest.reservation_id)
    conversation = await chat_repo.ensure_conversation(db, guest.reservation_id, ctx.language, now)
    messages = await chat_repo.list_messages(db, conversation.id)
    return GuestConversation(
        conversation_id=str(conversation.id),
        messages=[_chat_message(m) for m in messages],
        reservation=ReservationInfo(
            unit_name=ctx.unit_name,
            guest_first_name=ctx.guest_first_name,
            language=ctx.language,
        ),
    )


@router.post("/messages", operation_id="sendGuestMessage")
async def send_guest_message(
    body: SendMessageBody, request: Request, guest: CurrentGuest, db: DbDep
) -> SendMessageResult:
    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=422, detail="Message is empty")
    app = request.app
    try:
        app.state.guest_message_limiter.hit(guest.reservation_id)
    except RateLimited as exc:
        raise HTTPException(
            status_code=429,
            detail="You are sending messages too quickly, please wait a moment",
            headers={"Retry-After": str(exc.retry_after_s)},
        ) from None
    result = await handle_guest_message(
        db,
        llm=app.state.llm,
        playbook=app.state.playbook.get(),
        reservation_id=guest.reservation_id,
        text=text,
        now=datetime.now(UTC),
    )
    # The use case has committed; only now is it safe to tell the sockets.
    message = _chat_message(result.guest_message)
    reply = _chat_message(result.reply) if result.reply is not None else None
    topic = f"conversation:{result.conversation_id}"
    for item in (message, reply):
        if item is not None:
            app.state.hub.publish(
                topic, {"type": "message", "message": item.model_dump(mode="json")}
            )
    for ticket_id in result.ticket_ids:
        app.state.hub.publish("board", {"type": "ticket", "ticket_id": str(ticket_id)})
    return SendMessageResult(message=message, reply=reply)
