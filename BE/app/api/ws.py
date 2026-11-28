import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from fastapi import APIRouter, WebSocket

from app.adapters.db import chat_repo
from app.auth.cookies import GUEST_COOKIE, STAFF_COOKIE
from app.auth.deps import guest_from_ws_cookie, staff_from_ws_cookie
from app.config import get_settings
from app.db import SessionLocal
from app.domain.auth import Role
from app.realtime.hub import Hub, Subscription

router = APIRouter()

PING_S = 25
STAFF_ROLES = (Role.specialist, Role.manager)

# Application close codes. Sockets are accepted before closing with these: uvicorn turns a
# close *before* accept into HTTP 403, and browsers then see 1006 instead of the code.
CLOSE_UNAUTHORIZED = 4401
CLOSE_FORBIDDEN = 4403
CLOSE_POLICY = 1008
CLOSE_OVERFLOW = 1013

# Returns the close code to end the socket with, or None while the session is still allowed.
StillValid = Callable[[], Awaitable[int | None]]


def _origin_allowed(websocket: WebSocket) -> bool:
    """Browsers always send Origin for WebSockets; non-browser clients may omit it."""
    origin = websocket.headers.get("origin")
    return origin is None or origin == get_settings().app_base_url.rstrip("/")


async def _reject(websocket: WebSocket, code: int) -> None:
    await websocket.accept()
    await websocket.close(code=code)


async def _pump(websocket: WebSocket, sub: Subscription, ping_s: float) -> None:
    while True:
        if sub.dropped:
            await websocket.close(code=CLOSE_OVERFLOW)
            return
        try:
            event = await asyncio.wait_for(sub.queue.get(), timeout=ping_s)
        except TimeoutError:
            event = {"type": "ping"}
        await websocket.send_json(event)


async def _revalidate(websocket: WebSocket, still_valid: StillValid, ping_s: float) -> None:
    """Ends the socket once its session is revoked, expired or no longer allowed."""
    while True:
        await asyncio.sleep(ping_s)
        code = await still_valid()
        if code is not None:
            await websocket.close(code=code)
            return


async def _listen(websocket: WebSocket, hub: Hub, sub: Subscription, watchable: bool) -> None:
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return
        text = message.get("text")
        if text is None:  # binary frames are not part of the protocol: ignore them
            continue
        try:
            msg = json.loads(text)
        except ValueError:
            continue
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
    websocket: WebSocket, topics: set[str], watchable: bool, still_valid: StillValid
) -> None:
    hub: Hub = websocket.app.state.hub
    sub = hub.subscribe(topics)
    await websocket.accept()
    tasks = [
        asyncio.create_task(_pump(websocket, sub, PING_S)),
        asyncio.create_task(_listen(websocket, hub, sub, watchable)),
        asyncio.create_task(_revalidate(websocket, still_valid, PING_S)),
    ]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        hub.unsubscribe(sub)
        # Collects the cancellations and any disconnect errors so none are left unretrieved.
        await asyncio.gather(*tasks, return_exceptions=True)


async def _staff_close_code(raw: str | None) -> int | None:
    me = await staff_from_ws_cookie(raw)
    if me is None:
        return CLOSE_UNAUTHORIZED
    return None if me.role in STAFF_ROLES else CLOSE_FORBIDDEN


async def _guest_close_code(raw: str | None) -> int | None:
    guest = await guest_from_ws_cookie(raw)
    return None if guest is not None else CLOSE_UNAUTHORIZED


@router.websocket("/api/ws/staff")
async def staff_socket(websocket: WebSocket) -> None:
    if not _origin_allowed(websocket):
        await websocket.close(code=CLOSE_POLICY)
        return
    raw = websocket.cookies.get(STAFF_COOKIE)
    me = await staff_from_ws_cookie(raw)
    if me is None:
        await _reject(websocket, CLOSE_UNAUTHORIZED)
        return
    if me.role not in STAFF_ROLES:
        await _reject(websocket, CLOSE_FORBIDDEN)
        return
    await _serve(
        websocket,
        {"board", "console", f"user:{me.id}"},
        watchable=True,
        still_valid=lambda: _staff_close_code(raw),
    )


@router.websocket("/api/ws/guest")
async def guest_socket(websocket: WebSocket) -> None:
    if not _origin_allowed(websocket):
        await websocket.close(code=CLOSE_POLICY)
        return
    raw = websocket.cookies.get(GUEST_COOKIE)
    guest = await guest_from_ws_cookie(raw)
    if guest is None:
        await _reject(websocket, CLOSE_UNAUTHORIZED)
        return
    async with SessionLocal() as db:
        ctx = await chat_repo.reservation_context(db, guest.reservation_id)
        conversation = await chat_repo.ensure_conversation(
            db, guest.reservation_id, ctx.language, datetime.now(UTC)
        )
        await db.commit()
    await _serve(
        websocket,
        {f"conversation:{conversation.id}"},
        watchable=False,
        still_valid=lambda: _guest_close_code(raw),
    )
