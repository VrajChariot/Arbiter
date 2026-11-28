import asyncio
import contextlib
from datetime import UTC, datetime

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.adapters.db import chat_repo
from app.auth.deps import ws_guest, ws_staff
from app.db import SessionLocal
from app.realtime.hub import Hub, Subscription

router = APIRouter()

PING_S = 25


async def _pump(websocket: WebSocket, hub: Hub, sub: Subscription, ping_s: float) -> None:
    while True:
        try:
            event = await asyncio.wait_for(sub.queue.get(), timeout=ping_s)
        except TimeoutError:
            if sub.dropped:
                await websocket.close(code=1013)
                return
            event = {"type": "ping"}
        await websocket.send_json(event)


async def _listen(websocket: WebSocket, hub: Hub, sub: Subscription, watchable: bool) -> None:
    while True:
        msg = await websocket.receive_json()
        if not watchable or not isinstance(msg, dict):
            continue
        conversation_id = msg.get("conversation_id")
        if not isinstance(conversation_id, str):
            continue
        topic = f"conversation:{conversation_id}"
        if msg.get("type") == "watch":
            hub.add_topic(sub, topic)
        elif msg.get("type") == "unwatch":
            hub.remove_topic(sub, topic)


async def _serve(
    websocket: WebSocket, topics: set[str], watchable: bool, ping_s: float = PING_S
) -> None:
    hub: Hub = websocket.app.state.hub
    sub = hub.subscribe(topics)
    await websocket.accept()
    tasks = [
        asyncio.create_task(_pump(websocket, hub, sub, ping_s)),
        asyncio.create_task(_listen(websocket, hub, sub, watchable)),
    ]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        hub.unsubscribe(sub)
        for t in tasks:
            with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
                await t


@router.websocket("/api/ws/staff")
async def staff_socket(websocket: WebSocket) -> None:
    me = await ws_staff(websocket)
    if me is None:
        return
    await _serve(websocket, {"board", "console", f"user:{me.id}"}, watchable=True)


@router.websocket("/api/ws/guest")
async def guest_socket(websocket: WebSocket) -> None:
    guest = await ws_guest(websocket)
    if guest is None:
        return
    async with SessionLocal() as db:
        ctx = await chat_repo.reservation_context(db, guest.reservation_id)
        conversation = await chat_repo.ensure_conversation(
            db, guest.reservation_id, ctx.language, datetime.now(UTC)
        )
        await db.commit()
    await _serve(websocket, {f"conversation:{conversation.id}"}, watchable=False)
