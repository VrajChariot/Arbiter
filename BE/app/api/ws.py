import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable

import sqlalchemy as sa
from fastapi import APIRouter, WebSocket

from app.adapters.db.models import Conversation, Ticket
from app.auth.cookies import GUEST_COOKIE, STAFF_COOKIE
from app.auth.deps import guest_from_ws_cookie, staff_from_ws_cookie
from app.config import get_settings
from app.db import SessionLocal
from app.domain.auth import Role
from app.realtime.hub import Hub, Subscription
from app.realtime.topics import conversation_topic, staff_conversation_topic

router = APIRouter()

PING_S = 25
STAFF_ROLES = (Role.specialist, Role.manager)
WS_PROTOCOL = "arbiter.v1"
WS_TOKEN_PREFIX = "arbiter.token."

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


def _ws_token(websocket: WebSocket, cookie_name: str) -> tuple[str | None, str | None]:
    """Reads the per-tab subprotocol token when offered, falling back to cookies."""
    protocols: list[str] = list(websocket.scope.get("subprotocols") or [])
    if WS_PROTOCOL in protocols:
        for proto in protocols:
            if proto.startswith(WS_TOKEN_PREFIX):
                token = proto[len(WS_TOKEN_PREFIX) :]
                return (token or None), WS_PROTOCOL
        return None, WS_PROTOCOL
    return websocket.cookies.get(cookie_name), None


async def _reject(websocket: WebSocket, code: int, subprotocol: str | None = None) -> None:
    await websocket.accept(subprotocol=subprotocol)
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


async def _listen(
    websocket: WebSocket,
    hub: Hub,
    sub: Subscription,
    may_watch: Callable[[uuid.UUID], Awaitable[bool]] | None,
    staff: bool,
) -> None:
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
        if may_watch is None or not isinstance(msg, dict):
            continue
        raw_id = msg.get("conversation_id")
        if not isinstance(raw_id, str):
            continue
        try:
            conversation_id = uuid.UUID(raw_id)
        except ValueError:
            continue
        topics = [conversation_topic(conversation_id)]
        if staff:
            topics.append(staff_conversation_topic(conversation_id))
        if msg.get("type") == "watch":
            if await may_watch(conversation_id):
                for topic in topics:
                    hub.add_topic(sub, topic)
        elif msg.get("type") == "unwatch":
            for topic in topics:
                hub.remove_topic(sub, topic)


async def _serve(
    websocket: WebSocket,
    topics: set[str],
    may_watch: Callable[[uuid.UUID], Awaitable[bool]] | None,
    still_valid: StillValid,
    staff: bool,
    subprotocol: str | None = None,
) -> None:
    hub: Hub = websocket.app.state.hub
    sub = hub.subscribe(topics)
    await websocket.accept(subprotocol=subprotocol)
    tasks = [
        asyncio.create_task(_pump(websocket, sub, PING_S)),
        asyncio.create_task(_listen(websocket, hub, sub, may_watch, staff)),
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


def _staff_may_watch(staff_id: uuid.UUID, role: Role) -> Callable[[uuid.UUID], Awaitable[bool]]:
    """Managers watch every conversation; a specialist only the ones on their own tickets."""

    async def may_watch(conversation_id: uuid.UUID) -> bool:
        if role is Role.manager:
            return True
        async with SessionLocal() as db:
            owner_id = await db.scalar(
                sa.select(Ticket.guest_owner_user_id).where(
                    Ticket.conversation_id == conversation_id
                )
            )
        return owner_id == staff_id

    return may_watch


def _guest_may_watch(reservation_id: str) -> Callable[[uuid.UUID], Awaitable[bool]]:
    """A guest watches only the threads of their own stay."""

    async def may_watch(conversation_id: uuid.UUID) -> bool:
        async with SessionLocal() as db:
            conversation_reservation = await db.scalar(
                sa.select(Conversation.reservation_id).where(Conversation.id == conversation_id)
            )
        return conversation_reservation == reservation_id

    return may_watch


@router.websocket("/api/ws/staff")
async def staff_socket(websocket: WebSocket) -> None:
    if not _origin_allowed(websocket):
        await websocket.close(code=CLOSE_POLICY)
        return
    raw, subprotocol = _ws_token(websocket, STAFF_COOKIE)
    me = await staff_from_ws_cookie(raw)
    if me is None:
        await _reject(websocket, CLOSE_UNAUTHORIZED, subprotocol)
        return
    if me.role not in STAFF_ROLES:
        await _reject(websocket, CLOSE_FORBIDDEN, subprotocol)
        return
    await _serve(
        websocket,
        {"board", f"user:{me.id}"},
        may_watch=_staff_may_watch(me.id, me.role),
        still_valid=lambda: _staff_close_code(raw),
        staff=True,
        subprotocol=subprotocol,
    )


@router.websocket("/api/ws/guest")
async def guest_socket(websocket: WebSocket) -> None:
    if not _origin_allowed(websocket):
        await websocket.close(code=CLOSE_POLICY)
        return
    raw, subprotocol = _ws_token(websocket, GUEST_COOKIE)
    guest = await guest_from_ws_cookie(raw)
    if guest is None:
        await _reject(websocket, CLOSE_UNAUTHORIZED, subprotocol)
        return
    await _serve(
        websocket,
        set(),
        may_watch=_guest_may_watch(guest.reservation_id),
        still_valid=lambda: _guest_close_code(raw),
        staff=False,
        subprotocol=subprotocol,
    )
