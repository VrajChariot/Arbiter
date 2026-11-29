import json
import uuid
from typing import cast

import pytest
from fastapi import WebSocket

from app.api import ws as ws_api
from app.main import app
from app.realtime.topics import conversation_topic, staff_conversation_topic
from app.use_cases import call_summary, copilot
from tests.api.test_calls import (
    _as,
    _call_row,
    _fresh,
    _other_guest,
    _split,
    _start_call,
    _team,
    _ticket,
    _voice_turn,
)
from tests.api.test_guest import guest_session  # noqa: F401
from tests.api.test_voice import TOKEN, api_key, mock_gradium, ok_token  # noqa: F401

pytestmark = pytest.mark.usefixtures("guest_session")


@pytest.fixture(autouse=True)
def no_background_work(monkeypatch):
    """Guest messages and call ends spawn copilot and summary runs that outlive the test: they
    race the per-test TRUNCATE and consume the shared FakeLLM queue. These tests cover the
    routes; those runs are tested in test_ticket_copilot."""
    monkeypatch.setattr(call_summary, "on_call_ended", lambda app, call_id: None)
    monkeypatch.setattr(copilot, "on_utterance", lambda app, conversation_id: None)


async def _human_call(client, db):
    """A guest call handed to a specialist: claimed, so `human`. Returns the ids the tests need."""
    first, second, boss = await _team(db)
    ticket = await _ticket(client, db)
    await _fresh(db, ticket)
    ticket_id, conversation_id = ticket.id, ticket.conversation_id
    assert conversation_id is not None
    contact, other = _split(ticket, first, second)
    call_id = await _start_call(client, ticket)
    await _voice_turn(client, ticket, needs_human=True, handoff_reason="x", answered=False)
    async with _as(contact) as c:
        r = await c.post(f"/api/calls/{call_id}/claim")
        assert r.status_code == 200, r.text
    return ticket_id, conversation_id, call_id, contact, other, boss


class _Frames:
    """Stands in for a WebSocket: yields the given text frames, then disconnects."""

    def __init__(self, *frames: str) -> None:
        self._frames = list(frames)

    async def receive(self) -> dict:
        if not self._frames:
            return {"type": "websocket.disconnect"}
        return {"type": "websocket.receive", "text": self._frames.pop(0)}


async def test_ticket_call_is_returned_to_the_claimer(client, db):
    ticket_id, _, call_id, contact, _, _ = await _human_call(client, db)

    async with _as(contact) as c:
        r = await c.get(f"/api/tickets/{ticket_id}/call")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["call_id"] == call_id
    assert body["state"] == "human"
    assert body["claimed_by_id"] == str(contact.id)
    assert body["summary_ready"] is False


async def test_only_the_claimer_relays_rtc_to_the_guest(client, db):
    _, conversation_id, call_id, contact, other, _ = await _human_call(client, db)
    sub = app.state.hub.subscribe([conversation_topic(conversation_id)])
    offer = {"kind": "offer", "payload": {"sdp": "v=0"}}
    try:
        async with _as(contact) as c:
            r = await c.post(f"/api/calls/{call_id}/rtc", json=offer)
            assert r.status_code == 204, r.text
        event = sub.queue.get_nowait()
        assert event == {
            "type": "rtc",
            "call_id": call_id,
            "from": "staff",
            "kind": "offer",
            "payload": {"sdp": "v=0"},
        }

        async with _as(other) as c:
            r = await c.post(f"/api/calls/{call_id}/rtc", json=offer)
        assert r.status_code == 403
    finally:
        app.state.hub.unsubscribe(sub)


async def test_staff_rtc_refuses_answers_and_oversized_payloads(client, db):
    _, _, call_id, contact, _, _ = await _human_call(client, db)
    async with _as(contact) as c:
        r = await c.post(
            f"/api/calls/{call_id}/rtc", json={"kind": "answer", "payload": {"sdp": "v=0"}}
        )
        assert r.status_code == 422
        r = await c.post(
            f"/api/calls/{call_id}/rtc",
            json={"kind": "offer", "payload": {"sdp": "x" * (16 * 1024 + 1)}},
        )
        assert r.status_code == 413


async def test_guest_relays_answers_to_the_claimer_only(client, db):
    _, _, call_id, contact, _, _ = await _human_call(client, db)
    sub = app.state.hub.subscribe([f"user:{contact.id}"])
    try:
        r = await client.post(
            f"/api/guest/calls/{call_id}/rtc",
            json={"kind": "answer", "payload": {"sdp": "v=0"}},
        )
        assert r.status_code == 204, r.text
        event = sub.queue.get_nowait()
        assert event["type"] == "rtc"
        assert event["from"] == "guest"
        assert event["kind"] == "answer"

        r = await client.post(
            f"/api/guest/calls/{call_id}/rtc",
            json={"kind": "offer", "payload": {"sdp": "v=0"}},
        )
        assert r.status_code == 422

        async with _other_guest(db) as other:
            r = await other.post(
                f"/api/guest/calls/{call_id}/rtc",
                json={"kind": "answer", "payload": {"sdp": "v=0"}},
            )
            assert r.status_code == 404
    finally:
        app.state.hub.unsubscribe(sub)


async def test_ended_call_rejects_rtc(client, db):
    _, _, call_id, contact, _, _ = await _human_call(client, db)
    async with _as(contact) as c:
        r = await c.post(f"/api/calls/{call_id}/end")
        assert r.status_code == 200, r.text
        r = await c.post(f"/api/calls/{call_id}/rtc", json={"kind": "bye", "payload": {}})
    assert r.status_code == 409


async def test_end_is_claimer_only_and_idempotent(client, db):
    _, _, call_id, contact, other, _ = await _human_call(client, db)
    async with _as(other) as c:
        r = await c.post(f"/api/calls/{call_id}/end")
    assert r.status_code == 403

    async with _as(contact) as c:
        r = await c.post(f"/api/calls/{call_id}/end")
        assert r.status_code == 200, r.text
        assert r.json()["state"] == "ended"
        r = await c.post(f"/api/calls/{call_id}/end")
        assert r.status_code == 200, r.text

    call = await _call_row(db, call_id)
    assert call.state == "ended"
    assert call.ended_at is not None


async def test_manager_can_end_a_claimed_call(client, db):
    _, _, call_id, _, _, boss = await _human_call(client, db)
    async with _as(boss) as c:
        r = await c.post(f"/api/calls/{call_id}/end")
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "ended"


@pytest.mark.usefixtures("api_key")
async def test_staff_token_is_for_the_claimer_on_a_live_human_call(client, db, monkeypatch):
    seen = mock_gradium(monkeypatch, ok_token)
    _, _, call_id, contact, other, _ = await _human_call(client, db)

    async with _as(other) as c:
        r = await c.post("/api/voice/staff-token", json={"call_id": call_id})
    assert r.status_code == 403
    assert seen == []

    async with _as(contact) as c:
        r = await c.post("/api/voice/staff-token", json={"call_id": call_id})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["token"] == TOKEN
        assert body["voice_id"] == ("VOICE_DE" if body["language"] == "de" else "VOICE_EN")
        assert len(seen) == 1

        await c.post(f"/api/calls/{call_id}/end")
        r = await c.post("/api/voice/staff-token", json={"call_id": call_id})
    assert r.status_code == 409


async def test_staff_socket_watch_joins_both_topics_guest_socket_only_the_first(client, db):
    hub = app.state.hub
    cid = uuid.uuid4()
    watch = json.dumps({"type": "watch", "conversation_id": str(cid)})

    async def allow(_: uuid.UUID) -> bool:
        return True

    for staff in (True, False):
        sub = hub.subscribe(set())
        try:
            await ws_api._listen(cast(WebSocket, _Frames(watch)), hub, sub, allow, staff=staff)
            assert conversation_topic(cid) in sub.topics
            assert (staff_conversation_topic(cid) in sub.topics) is staff
        finally:
            hub.unsubscribe(sub)
