import asyncio
import contextlib

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.auth.deps import ws_guest, ws_staff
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
    # Topic `conversation:{id}` is added once conversations exist (plan 3.1).
    await _serve(websocket, set(), watchable=False)
