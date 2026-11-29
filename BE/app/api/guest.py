import uuid

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db import chat_repo, ticket_views
from app.adapters.db.models import Conversation, Message
from app.auth.deps import CurrentGuest, DbDep
from app.auth.ratelimit import RateLimited
from app.db import SessionLocal
from app.domain.chat import (
    ChatMessage,
    GuestThread,
    GuestTicket,
    GuestTurnResult,
    ReservationInfo,
    SendMessageBody,
    StartRequestBody,
)
from app.domain.enums import ConversationOwner
from app.runtime.tasks import spawn
from app.use_cases.handle_guest_message import (
    DraftNotFound,
    ThreadClosed,
    TicketNotInReservation,
    TurnResult,
    handle_guest_message,
)
from app.use_cases.suggestions import precompute_suggestions

router = APIRouter(prefix="/api/guest", tags=["guest"])


def _chat_message(message: Message) -> ChatMessage:
    kind = "emergency" if (message.llm_meta or {}).get("kind") == "emergency" else "text"
    return ChatMessage(
        id=str(message.id), role=message.role, text=message.text, at=message.at, kind=kind
    )


def _checked_text(raw: str) -> str:
    text = raw.strip()
    if not text:
        raise HTTPException(status_code=422, detail="Message is empty")
    return text


def _draft_id(raw: str | None) -> uuid.UUID | None:
    if raw is None:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid draft conversation") from None


def _limit(request: Request, reservation_id: str) -> None:
    try:
        request.app.state.guest_message_limiter.hit(reservation_id)
    except RateLimited as exc:
        raise HTTPException(
            status_code=429,
            detail="You are sending messages too quickly, please wait a moment",
            headers={"Retry-After": str(exc.retry_after_s)},
        ) from None


async def _respond(
    request: Request, db: AsyncSession, reservation_id: str, result: TurnResult
) -> GuestTurnResult:
    app = request.app
    # The use case has committed; only now is it safe to tell the sockets and send mail.
    ctx = await chat_repo.reservation_context(db, reservation_id)
    all_messages = await chat_repo.list_messages(db, result.conversation_id)
    cases = await ticket_views.list_guest_cases(
        db, conversation_id=result.conversation_id, messages=all_messages, language=ctx.language
    )
    message = _chat_message(result.guest_message)
    reply = _chat_message(result.reply) if result.reply is not None else None
    topic = f"conversation:{result.conversation_id}"
    for item in (message, reply):
        if item is not None:
            app.state.hub.publish(
                topic, {"type": "message", "message": item.model_dump(mode="json")}
            )
    if result.ticket_ids:
        app.state.hub.publish(
            topic, {"type": "cases", "cases": [c.model_dump(mode="json") for c in cases]}
        )
    for ticket_id in dict.fromkeys(
        [*result.ticket_ids, *result.split_ticket_ids, *result.fix_ticket_ids]
    ):
        app.state.hub.publish("board", {"type": "ticket", "ticket_id": str(ticket_id)})
    conversation = await db.get(Conversation, result.conversation_id)
    if conversation is not None and conversation.owner == ConversationOwner.human:
        spawn(
            precompute_suggestions(
                SessionLocal,
                llm=app.state.llm,
                playbook=app.state.playbook.get(),
                hub=app.state.hub,
                conversation_id=result.conversation_id,
                now=app.state.clock.now(),
            ),
            name=f"suggestions:{result.conversation_id}",
        )
    if result.deliveries and getattr(app.state, "notifier", None) is not None:
        await app.state.notifier.deliver(result.deliveries)
    return GuestTurnResult(
        conversation_id=str(result.conversation_id),
        ticket_id=str(result.ticket_id) if result.ticket_id is not None else None,
        merged=result.merged,
        split_ticket_ids=[str(t) for t in result.split_ticket_ids],
        message=message,
        reply=reply,
        cases=cases,
    )


@router.get("/tickets", operation_id="guestTickets")
async def guest_tickets(guest: CurrentGuest, db: DbDep) -> list[GuestTicket]:
    return await ticket_views.list_guest_tickets(db, guest.reservation_id)


@router.get("/tickets/{ticket_id}", operation_id="guestTicket")
async def guest_ticket(
    ticket_id: uuid.UUID, request: Request, guest: CurrentGuest, db: DbDep
) -> GuestThread:
    ticket = await chat_repo.ticket_in_reservation(db, ticket_id, guest.reservation_id)
    rows = await ticket_views.list_guest_tickets(db, guest.reservation_id, ticket_id=ticket_id)
    conversation = (
        await db.get(Conversation, ticket.conversation_id)
        if ticket is not None and ticket.conversation_id is not None
        else None
    )
    if conversation is None or not rows:
        raise HTTPException(status_code=404, detail="Request not found")
    ctx = await chat_repo.reservation_context(db, guest.reservation_id)
    messages = await chat_repo.list_messages(db, conversation.id)
    cases = await ticket_views.list_guest_cases(
        db, conversation_id=conversation.id, messages=messages, language=ctx.language
    )
    return GuestThread(
        ticket=rows[0],
        conversation_id=str(conversation.id),
        owner=conversation.owner.value,
        messages=[_chat_message(m) for m in messages],
        cases=cases,
        reservation=ReservationInfo(
            unit_name=ctx.unit_name,
            guest_first_name=ctx.guest_first_name,
            language=ctx.language,
        ),
    )


@router.post("/tickets/{ticket_id}/messages", operation_id="sendGuestTicketMessage")
async def send_guest_ticket_message(
    ticket_id: uuid.UUID, body: SendMessageBody, request: Request, guest: CurrentGuest, db: DbDep
) -> GuestTurnResult:
    text = _checked_text(body.text)
    _limit(request, guest.reservation_id)
    app = request.app
    try:
        result = await handle_guest_message(
            db,
            llm=app.state.llm,
            playbook=app.state.playbook.get(),
            reservation_id=guest.reservation_id,
            text=text,
            now=app.state.clock.now(),
            ticket_id=ticket_id,
            web_lookup=getattr(app.state, "web_lookup", None),
            notifier=getattr(app.state, "notifier", None),
            channel=body.channel,
        )
    except TicketNotInReservation:
        raise HTTPException(status_code=404, detail="Request not found") from None
    except ThreadClosed:
        raise HTTPException(
            status_code=409, detail="This request is resolved. Start a new request."
        ) from None
    return await _respond(request, db, guest.reservation_id, result)


@router.post("/requests", operation_id="startGuestRequest")
async def start_guest_request(
    body: StartRequestBody, request: Request, guest: CurrentGuest, db: DbDep
) -> GuestTurnResult:
    text = _checked_text(body.text)
    draft_id = _draft_id(body.draft_conversation_id)
    _limit(request, guest.reservation_id)
    app = request.app
    try:
        result = await handle_guest_message(
            db,
            llm=app.state.llm,
            playbook=app.state.playbook.get(),
            reservation_id=guest.reservation_id,
            text=text,
            now=app.state.clock.now(),
            draft_conversation_id=draft_id,
            web_lookup=getattr(app.state, "web_lookup", None),
            notifier=getattr(app.state, "notifier", None),
            channel=body.channel,
        )
    except DraftNotFound:
        raise HTTPException(status_code=404, detail="Request not found") from None
    return await _respond(request, db, guest.reservation_id, result)
