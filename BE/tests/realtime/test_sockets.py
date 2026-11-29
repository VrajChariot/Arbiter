import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.typing import Subprotocol

from app.adapters.db.models import AuthSession, User
from app.api import ws as ws_api
from app.auth import sessions
from app.auth.cookies import GUEST_COOKIE, STAFF_COOKIE
from app.domain.auth import Role
from app.main import app
from app.use_cases.guest_links import issue_guest_link
from tests.api.test_guest import decision
from tests.realtime.conftest import PASSWORD, RSV_A, RSV_B

pytestmark = pytest.mark.usefixtures("arbio")

QUIET_S = 0.3


async def login(http, email: str, previous: str | None = None) -> str:
    """Logs in as a browser would: presenting the cookie it already holds, if any."""
    client = await http()
    headers = cookie_header(STAFF_COOKIE, previous) if previous else {}
    r = await client.post(
        "/api/auth/login", json={"email": email, "password": PASSWORD}, headers=headers
    )
    assert r.status_code == 200
    return r.cookies[STAFF_COOKIE]


async def guest_login(http, db, reservation_id: str) -> str:
    url = await issue_guest_link(db, reservation_id, None)
    await db.commit()
    client = await http()
    r = await client.post("/api/auth/guest/exchange", json={"token": url.rsplit("/g/", 1)[1]})
    assert r.status_code == 200
    return r.cookies[GUEST_COOKIE]


def cookie_header(name: str, raw: str) -> dict[str, str]:
    return {"Cookie": f"{name}={raw}"}


async def open_socket(base: str, path: str, cookie_name: str | None, raw: str | None, origin=None):
    headers = cookie_header(cookie_name, raw) if cookie_name and raw else {}
    return await connect(f"{base}{path}", additional_headers=headers, origin=origin)


async def close_code(ws, wait_s: float = 5.0) -> int:
    """Drains frames until the server closes the socket; returns the close code."""

    async def drain() -> None:
        while True:
            await ws.recv()

    try:
        await asyncio.wait_for(drain(), wait_s)
    except ConnectionClosed as exc:
        assert exc.rcvd is not None
        return exc.rcvd.code
    raise AssertionError("socket stayed open")


async def assert_quiet(ws) -> None:
    """Nothing is delivered and the socket stays open for QUIET_S."""
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(ws.recv(), QUIET_S)


async def next_event(ws, wait_s: float = 2.0) -> dict:
    return json.loads(await asyncio.wait_for(ws.recv(), wait_s))


@pytest.fixture
def fast_ping(monkeypatch):
    monkeypatch.setattr(ws_api, "PING_S", 0.1)


# --- handshake and authorisation -------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "cookie_name"), [("/api/ws/staff", STAFF_COOKIE), ("/api/ws/guest", GUEST_COOKIE)]
)
async def test_missing_cookie_is_accepted_then_closed_4401(live_server, path, cookie_name):
    ws = await open_socket(live_server, path, None, None)
    async with ws:
        assert await close_code(ws) == 4401


async def test_field_role_cannot_open_staff_socket(live_server, staff_users, db):
    raw, _ = await sessions.create_staff_session(db, staff_users["field"].id)
    await db.commit()
    ws = await open_socket(live_server, "/api/ws/staff", STAFF_COOKIE, raw)
    async with ws:
        assert await close_code(ws) == 4403


async def test_foreign_origin_is_refused(live_server, http, staff_users):
    raw = await login(http, staff_users["specialist"].email)
    with pytest.raises(InvalidStatus):
        await open_socket(
            live_server, "/api/ws/staff", STAFF_COOKIE, raw, origin="https://evil.example"
        )


async def test_app_origin_and_no_origin_are_allowed(live_server, http, staff_users):
    raw = await login(http, staff_users["specialist"].email)
    for origin in ("http://localhost:5173", None):
        ws = await open_socket(live_server, "/api/ws/staff", STAFF_COOKIE, raw, origin=origin)
        async with ws:
            await assert_quiet(ws)


# --- frames ----------------------------------------------------------------------------


async def test_malformed_and_binary_frames_do_not_kill_socket(live_server, http, staff_users):
    raw = await login(http, staff_users["specialist"].email)
    ws = await open_socket(live_server, "/api/ws/staff", STAFF_COOKIE, raw)
    async with ws:
        await ws.send("not json {")
        await ws.send("[1, 2]")
        await ws.send(b"\x00\xff")
        await assert_quiet(ws)
        app.state.hub.publish("board", {"type": "ticket.updated", "id": "t1"})
        assert (await next_event(ws))["id"] == "t1"


# --- topic isolation -------------------------------------------------------------------


async def test_staff_receives_board_but_not_unwatched_conversation(live_server, http, staff_users):
    raw = await login(http, staff_users["specialist"].email)
    ws = await open_socket(live_server, "/api/ws/staff", STAFF_COOKIE, raw)
    async with ws:
        app.state.hub.publish("conversation:other", {"type": "message", "id": "leak"})
        app.state.hub.publish("board", {"type": "ticket.updated", "id": "board-1"})
        assert (await next_event(ws))["id"] == "board-1"


async def test_staff_watch_then_unwatch_controls_conversation_events(
    live_server, http, staff_users
):
    conversation_id = str(uuid.uuid4())
    topic = f"conversation:{conversation_id}"
    raw = await login(http, staff_users["manager"].email)  # managers may watch any conversation
    ws = await open_socket(live_server, "/api/ws/staff", STAFF_COOKIE, raw)
    async with ws:
        await ws.send(json.dumps({"type": "watch", "conversation_id": conversation_id}))
        await asyncio.sleep(0.05)
        app.state.hub.publish(topic, {"type": "message", "id": "m1"})
        assert (await next_event(ws))["id"] == "m1"
        await ws.send(json.dumps({"type": "unwatch", "conversation_id": conversation_id}))
        await asyncio.sleep(0.05)
        app.state.hub.publish(topic, {"type": "message", "id": "m2"})
        await assert_quiet(ws)


async def test_specialist_cannot_watch_a_conversation_of_another_contact(
    live_server, http, staff_users
):
    conversation_id = str(uuid.uuid4())  # no ticket of theirs is bound to it
    raw = await login(http, staff_users["specialist"].email)
    ws = await open_socket(live_server, "/api/ws/staff", STAFF_COOKIE, raw)
    async with ws:
        await ws.send(json.dumps({"type": "watch", "conversation_id": conversation_id}))
        await asyncio.sleep(0.05)
        app.state.hub.publish(f"conversation:{conversation_id}", {"type": "message", "id": "leak"})
        await assert_quiet(ws)


async def test_guest_cannot_watch_another_conversation(live_server, http, db, llm):
    guest_a = await guest_login(http, db, RSV_A)
    guest_b = await guest_login(http, db, RSV_B)
    ws_a = await open_socket(live_server, "/api/ws/guest", GUEST_COOKIE, guest_a)
    ws_b = await open_socket(live_server, "/api/ws/guest", GUEST_COOKIE, guest_b)
    async with ws_a, ws_b:
        llm.outcomes = [decision(category="question", case_type_id="", answered=True)]
        first = await (await http()).post(
            "/api/guest/requests",
            json={"text": "hello"},
            headers=cookie_header(GUEST_COOKIE, guest_a),
        )
        assert first.status_code == 200
        conv_a = first.json()["conversation_id"]
        await ws_a.send(json.dumps({"type": "watch", "conversation_id": conv_a}))
        await ws_b.send(json.dumps({"type": "watch", "conversation_id": conv_a}))
        await asyncio.sleep(0.05)

        r = await (await http()).post(
            "/api/guest/requests",
            json={"text": "hello again", "draft_conversation_id": conv_a},
            headers=cookie_header(GUEST_COOKIE, guest_a),
        )
        assert r.status_code == 200

        # Guest A's own socket gets the conversation traffic; guest B's gets none of it.
        assert (await next_event(ws_a))["type"]
        await assert_quiet(ws_b)


# --- dropped subscriber ----------------------------------------------------------------


async def test_slow_consumer_is_closed_1013(live_server, http, staff_users):
    raw = await login(http, staff_users["specialist"].email)
    ws = await open_socket(live_server, "/api/ws/staff", STAFF_COOKIE, raw)
    async with ws:
        await asyncio.sleep(0.05)
        # Synchronous burst: the server cannot drain between publishes, so the queue overflows.
        for i in range(500):
            app.state.hub.publish("board", {"type": "ticket.updated", "id": str(i)})
        assert await close_code(ws) == 1013


# --- session revalidation --------------------------------------------------------------


async def test_logout_closes_open_staff_socket(live_server, http, staff_users, fast_ping):
    raw = await login(http, staff_users["specialist"].email)
    ws = await open_socket(live_server, "/api/ws/staff", STAFF_COOKIE, raw)
    async with ws:
        r = await (await http()).post("/api/auth/logout", headers=cookie_header(STAFF_COOKIE, raw))
        assert r.status_code == 204
        assert await close_code(ws) == 4401


async def test_relogin_closes_previous_staff_socket(live_server, http, staff_users, fast_ping):
    old = await login(http, staff_users["specialist"].email)
    ws = await open_socket(live_server, "/api/ws/staff", STAFF_COOKIE, old)
    async with ws:
        await login(http, staff_users["specialist"].email, previous=old)
        assert await close_code(ws) == 4401


async def test_role_downgrade_closes_staff_socket_4403(
    live_server, http, staff_users, db, session_factory, fast_ping
):
    raw = await login(http, staff_users["specialist"].email)
    ws = await open_socket(live_server, "/api/ws/staff", STAFF_COOKIE, raw)
    async with ws:
        async with session_factory() as s:
            await s.execute(
                update(User).where(User.id == staff_users["specialist"].id).values(role=Role.field)
            )
            await s.commit()
        assert await close_code(ws) == 4403


async def test_expired_session_closes_socket_4401(
    live_server, http, staff_users, session_factory, fast_ping
):
    raw = await login(http, staff_users["specialist"].email)
    ws = await open_socket(live_server, "/api/ws/staff", STAFF_COOKIE, raw)
    async with ws:
        async with session_factory() as s:
            await s.execute(
                update(AuthSession)
                .where(AuthSession.user_id == staff_users["specialist"].id)
                .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
            await s.commit()
        assert await close_code(ws) == 4401


async def test_guest_socket_closes_when_guest_session_revoked(live_server, http, db, fast_ping):
    raw = await guest_login(http, db, RSV_A)
    ws = await open_socket(live_server, "/api/ws/guest", GUEST_COOKIE, raw)
    async with ws:
        r = await (await http()).post(
            "/api/auth/guest/logout", headers=cookie_header(GUEST_COOKIE, raw)
        )
        assert r.status_code == 204
        assert await close_code(ws) == 4401


async def test_subprotocol_tab_tokens_isolate_sockets_on_same_browser(live_server, staff_users, db):
    spec_token, _ = await sessions.create_staff_session(db, staff_users["specialist"].id)
    mgr_token, _ = await sessions.create_staff_session(db, staff_users["manager"].id)
    await db.commit()

    # Even when the browser sends specialist's cookie on every upgrade, each tab's subprotocol wins.
    shared_cookie = cookie_header(STAFF_COOKIE, spec_token)
    ws_spec = await connect(
        f"{live_server}/api/ws/staff",
        additional_headers=shared_cookie,
        subprotocols=[Subprotocol("arbiter.v1"), Subprotocol(f"arbiter.token.{spec_token}")],
    )
    ws_mgr = await connect(
        f"{live_server}/api/ws/staff",
        additional_headers=shared_cookie,
        subprotocols=[Subprotocol("arbiter.v1"), Subprotocol(f"arbiter.token.{mgr_token}")],
    )
    ws_anon = await connect(
        f"{live_server}/api/ws/staff",
        additional_headers=shared_cookie,
        subprotocols=[Subprotocol("arbiter.v1")],
    )
    async with ws_spec, ws_mgr, ws_anon:
        assert ws_spec.subprotocol == "arbiter.v1"
        assert ws_mgr.subprotocol == "arbiter.v1"
        assert await close_code(ws_anon) == 4401

        app.state.hub.publish(
            f"user:{staff_users['manager'].id}", {"type": "notification", "who": "manager"}
        )
        ev = await next_event(ws_mgr)
        assert ev["who"] == "manager"
        await assert_quiet(ws_spec)
