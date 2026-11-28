"""Staff console API (plan 6.1-6.2): queue, detail, context, takeover, release, nudge, reply."""

import uuid
from collections.abc import Awaitable

from fastapi import APIRouter, HTTPException, Request

from app.adapters.db.console_repo import (
    _to_console_message,
    load_context,
    load_detail,
    load_queue,
)
from app.auth.deps import DbDep, StaffRead
from app.domain.chat import ChatMessage
from app.domain.console import (
    ConsoleMessage,
    ConversationContext,
    ConversationDetail,
    HumanMessageBody,
    NudgeBody,
    QueueResponse,
    TakeoverResponse,
)
from app.domain.enums import MessageRole
from app.realtime.hub import Hub
from app.use_cases import ownership
from app.use_cases.ownership import ConsoleConflict, ConsoleNotFound, OwnershipResult

router = APIRouter(prefix="/api", tags=["console"])


async def _guarded[T](call: Awaitable[T]) -> T:
    try:
        return await call
    except ConsoleConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except ConsoleNotFound:
        raise HTTPException(status_code=404, detail="Conversation not found") from None


def _publish_console(hub: Hub, conversation_id: uuid.UUID) -> None:
    hub.publish("console", {"type": "queue"})
    hub.publish("console", {"type": "conversation", "conversation_id": str(conversation_id)})


def _owner_response(conversation_id: uuid.UUID, result: OwnershipResult) -> TakeoverResponse:
    conv = result.conversation
    return TakeoverResponse(
        conversation_id=conversation_id,
        owner=conv.owner,
        owner_user_id=conv.owner_user_id,
        owner_name=result.owner_name,
    )


@router.get("/console/queue", operation_id="consoleQueue")
async def console_queue(_: StaffRead, db: DbDep) -> QueueResponse:
    return QueueResponse(items=await load_queue(db))


@router.get("/conversations/{conversation_id}", operation_id="getConversation")
async def get_conversation(
    conversation_id: uuid.UUID, me: StaffRead, db: DbDep
) -> ConversationDetail:
    detail = await load_detail(db, conversation_id, me.id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return detail


@router.get("/conversations/{conversation_id}/context", operation_id="conversationContext")
async def conversation_context(
    conversation_id: uuid.UUID, _: StaffRead, db: DbDep
) -> ConversationContext:
    context = await load_context(db, conversation_id)
    if context is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return context


@router.post("/conversations/{conversation_id}/takeover", operation_id="takeover")
async def takeover(
    conversation_id: uuid.UUID, request: Request, me: StaffRead, db: DbDep
) -> TakeoverResponse:
    result = await _guarded(
        ownership.takeover(db, conversation_id, me, request.app.state.clock.now())
    )
    await db.commit()
    _publish_console(request.app.state.hub, conversation_id)
    return _owner_response(conversation_id, result)


@router.post("/conversations/{conversation_id}/release", operation_id="release")
async def release(
    conversation_id: uuid.UUID, request: Request, me: StaffRead, db: DbDep
) -> TakeoverResponse:
    result = await _guarded(
        ownership.release(db, conversation_id, me, request.app.state.clock.now())
    )
    await db.commit()
    _publish_console(request.app.state.hub, conversation_id)
    return _owner_response(conversation_id, result)


@router.post("/conversations/{conversation_id}/nudge", operation_id="nudgeAgent")
async def nudge_agent(
    conversation_id: uuid.UUID, body: NudgeBody, request: Request, me: StaffRead, db: DbDep
) -> ConsoleMessage:
    result = await _guarded(
        ownership.nudge(db, conversation_id, me, body.text.strip(), request.app.state.clock.now())
    )
    await db.commit()
    _publish_console(request.app.state.hub, conversation_id)
    return _to_console_message(result.notes[0])


@router.post("/conversations/{conversation_id}/messages", operation_id="sendHumanMessage")
async def send_human_message(
    conversation_id: uuid.UUID,
    body: HumanMessageBody,
    request: Request,
    me: StaffRead,
    db: DbDep,
) -> ConsoleMessage:
    app = request.app
    message, _channel = await _guarded(
        ownership.send_human(
            db,
            conversation_id,
            me,
            body.model_copy(update={"text": body.text.strip()}),
            app.state.clock.now(),
            app.state.playbook.get(),
        )
    )
    await db.commit()
    guest_view = ChatMessage(
        id=str(message.id), role=MessageRole.human, text=message.text, at=message.at
    )
    app.state.hub.publish(
        f"conversation:{conversation_id}",
        {"type": "message", "message": guest_view.model_dump(mode="json")},
    )
    _publish_console(app.state.hub, conversation_id)
    return _to_console_message(message)
