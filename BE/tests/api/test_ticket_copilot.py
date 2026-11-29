import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from pydantic import BaseModel
from sqlalchemy import select

from app.adapters.db.models import Conversation, Notification, TaskRow, Ticket, TicketEventRow, User
from app.domain.auth import Role
from app.domain.enums import ConversationOwner
from app.main import app
from app.ports.llm import LLMResult
from app.realtime.topics import conversation_topic, staff_conversation_topic
from app.use_cases import copilot
from tests.api.test_calls import (
    _age,
    _as,
    _split,
    _start_call,
    _team,
    _ticket,
    _voice_turn,
)
from tests.api.test_guest import decision, guest_session  # noqa: F401
from tests.api.test_ticket_access import _user
from tests.fakes import FakeLLM

pytestmark = pytest.mark.usefixtures("guest_session")

PING = {
    "kind": "action",
    "title": "Ask maintenance",
    "body": "Check the boiler",
    "reason": "Hot water is off",
    "source": "playbook",
    "action": {"id": "ping_team", "label": "Ping maintenance", "team": "maintenance"},
}
TASK = {
    "kind": "action",
    "title": "Book a plumber",
    "body": "Plumber needed",
    "reason": "Hot water is off",
    "source": "playbook",
    "action": {
        "id": "create_task",
        "label": "Add task",
        "team": "maintenance",
        "title": "Book plumber for hot water",
    },
}
BAD_TEAM = {
    "kind": "action",
    "title": "Ping nobody",
    "body": "x",
    "reason": "x",
    "source": "x",
    "action": {"id": "ping_team", "label": "x", "team": "nonsense"},
}
SAY = {
    "kind": "say_this",
    "title": "Offer a time",
    "body": "A plumber can come at 4 pm.",
    "reason": "Guest asks when",
    "source": "case",
}
FACT = {
    "kind": "fact",
    "title": "Boiler is old",
    "body": "The boiler is 15 years old.",
    "reason": "Likely cause",
    "source": "unit",
}


class RoutedLLM:
    """Answers copilot calls from `sets` (the last repeats) and passes every other call on to the
    scripted triage model. `hang_first` makes the first copilot call wait until it is cancelled."""

    def __init__(self, base: FakeLLM, sets: list[list[dict[str, Any]]], *, hang_first=False):
        self.base = base
        self.sets = sets
        self.hang_first = hang_first
        self.copilot_calls = 0
        self.cancelled = 0

    async def generate_json[T: BaseModel](
        self, *, tier, system: str, prompt: str, schema: type[T], timeout_s: float = 20
    ) -> LLMResult[T]:
        if schema is not copilot.CopilotOutput:
            return await self.base.generate_json(
                tier=tier, system=system, prompt=prompt, schema=schema, timeout_s=timeout_s
            )
        self.copilot_calls += 1
        if self.hang_first and self.copilot_calls == 1:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        widgets = self.sets[min(self.copilot_calls, len(self.sets)) - 1]
        return LLMResult(
            value=schema.model_validate({"widgets": widgets}),
            model="fake-lite",
            input_tokens=1,
            output_tokens=1,
            latency_ms=1,
        )


def _route(*sets: list[dict[str, Any]], hang_first=False) -> RoutedLLM:
    base = app.state.llm
    llm = RoutedLLM(
        base if isinstance(base, FakeLLM) else base.base, list(sets), hang_first=hang_first
    )
    app.state.llm = llm
    return llm


async def _settle(cid: uuid.UUID, *, titles: list[str] | None = None, wait_s: float = 3.0):
    """Waits for the background run to publish the wanted widget set for this conversation."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_s
    while loop.time() < deadline:
        widgets = copilot.current_widgets(app, cid)
        if widgets and (titles is None or [w.title for w in widgets] == titles):
            return [w.model_dump(mode="json") for w in widgets]
        await asyncio.sleep(0.02)
    raise AssertionError(f"copilot never stored {titles or 'widgets'}")


async def _idle(cid: uuid.UUID) -> None:
    """Waits until no copilot run is pending for this conversation."""
    lane = copilot._lane(app, cid)
    if lane.pending is not None:
        await asyncio.gather(lane.pending, return_exceptions=True)


async def _events(sub, kind: str = "copilot") -> list[dict]:
    out = []
    while not sub.queue.empty():
        event = sub.queue.get_nowait()
        if event["type"] == kind:
            out.append(event)
    return out


async def _claimed_call(client, db) -> tuple[Ticket, str, User, User, User]:
    """A ticket on a live call that the second specialist has claimed, plus a maintenance user."""
    first, second, _ = await _team(db)
    maint = await _user(db, "mo@arbiter.test", "Mo", Role.specialist)
    maint.team = "maintenance"
    await db.commit()
    ticket = await _ticket(client, db)
    contact, other = _split(ticket, first, second)
    call_id = await _start_call(client, ticket)
    await _voice_turn(client, ticket, needs_human=True, handoff_reason="x", answered=False)
    await _age(db, call_id, 21)
    async with _as(other) as c:
        r = await c.post(f"/api/calls/{call_id}/claim")
        assert r.status_code == 200, r.text
    return ticket, call_id, contact, other, maint


async def _chat_owned(client, db) -> tuple[Ticket, uuid.UUID, User, User, User, User]:
    """A chat-only ticket (no call) whose guest contact has taken the conversation over.

    Returns the ticket, its conversation id, the contact, another specialist, a manager and a
    maintenance user."""
    first, second, boss = await _team(db)
    maint = await _user(db, "mo@arbiter.test", "Mo", Role.specialist)
    maint.team = "maintenance"
    await db.commit()
    ticket = await _ticket(client, db)
    contact, other = _split(ticket, first, second)
    assert ticket.conversation_id is not None
    return ticket, ticket.conversation_id, contact, other, boss, maint


@pytest.fixture
def no_debounce(monkeypatch):
    monkeypatch.setattr(copilot, "DEBOUNCE_S", 0)


@pytest_asyncio.fixture(autouse=True)
async def _drain_background(client, db):
    """Waits for copilot and summary runs this test started, so none outlive its data."""
    yield
    pending = [
        t
        for t in asyncio.all_tasks()
        if (t.get_name() or "").startswith(("copilot:", "call-summary:"))
    ]
    await asyncio.gather(*pending, return_exceptions=True)
    app.state.copilot_lanes = {}


async def test_copilot_runs_for_a_human_owned_chat_without_any_call(client, db, no_debounce):
    ticket, cid, contact, _, _, _ = await _chat_owned(client, db)
    llm = _route([SAY, FACT])
    staff_sub = app.state.hub.subscribe([staff_conversation_topic(cid)])
    guest_sub = app.state.hub.subscribe([conversation_topic(cid)])

    async with _as(contact) as c:
        r = await c.post(f"/api/tickets/{ticket.id}/takeover")
        assert r.status_code == 200, r.text
        shown = await _settle(cid)
        await _idle(cid)

        assert [w["title"] for w in shown] == ["Offer a time", "Boiler is old"]
        r = await c.get(f"/api/tickets/{ticket.id}/copilot")
        assert r.status_code == 200, r.text
        assert [w["id"] for w in r.json()["widgets"]] == [w["id"] for w in shown]
        assert r.json()["applied"] == []

    [event] = await _events(staff_sub)
    assert event["conversation_id"] == str(cid)
    assert event["call_id"] is None
    assert [w["title"] for w in event["widgets"]] == ["Offer a time", "Boiler is old"]
    # the guest's own topic never carries a copilot event
    assert await _events(guest_sub) == []
    assert llm.copilot_calls == 1
    assert (await db.get(Conversation, cid)) is not None


async def test_each_run_replaces_the_set_and_staff_messages_trigger_runs(client, db, no_debounce):
    ticket, cid, contact, _, _, _ = await _chat_owned(client, db)
    llm = _route([SAY, FACT], [PING], [TASK])
    staff_sub = app.state.hub.subscribe([staff_conversation_topic(cid)])

    async with _as(contact) as c:
        await c.post(f"/api/tickets/{ticket.id}/takeover")
        await _settle(cid, titles=["Offer a time", "Boiler is old"])
        await _idle(cid)

        # a new guest chat message: the set is replaced, nothing of the old one is kept
        llm.base.outcomes = [decision(category="question", case_type_id="", answered=True)]
        r = await client.post(
            f"/api/guest/tickets/{ticket.id}/messages", json={"text": "Still no hot water"}
        )
        assert r.status_code == 200, r.text
        await _settle(cid, titles=["Ask maintenance"])
        await _idle(cid)

        # a message from the specialist runs it again
        r = await c.post(f"/api/tickets/{ticket.id}/messages", json={"text": "On it"})
        assert r.status_code == 200, r.text
        await _settle(cid, titles=["Book a plumber"])
        await _idle(cid)

        state = (await c.get(f"/api/tickets/{ticket.id}/copilot")).json()
        assert [w["title"] for w in state["widgets"]] == ["Book a plumber"]

    sets = [[w["title"] for w in e["widgets"]] for e in await _events(staff_sub)]
    assert sets == [
        ["Offer a time", "Boiler is old"],
        ["Ask maintenance"],
        ["Book a plumber"],
    ]
    assert llm.copilot_calls == 3


async def test_a_newer_message_cancels_the_run_in_flight_and_runs_are_capped(
    client, db, monkeypatch
):
    ticket, cid, contact, _, _, _ = await _chat_owned(client, db)
    monkeypatch.setattr(copilot, "DEBOUNCE_S", 0)
    llm = _route([SAY], [FACT], hang_first=True)
    async with _as(contact) as c:
        await c.post(f"/api/tickets/{ticket.id}/takeover")  # first run hangs in the model
        for _ in range(100):
            if llm.copilot_calls:
                break
            await asyncio.sleep(0.01)
        copilot.on_utterance(app, cid)  # supersedes it
        shown = await _settle(cid)
        await _idle(cid)
    assert [w["title"] for w in shown] == ["Boiler is old"]
    assert llm.cancelled == 1

    monkeypatch.setattr(copilot, "MAX_RUNS_PER_MINUTE", 3)
    for _ in range(5):
        copilot.on_utterance(app, cid)
        await _idle(cid)
    assert llm.copilot_calls == 3  # one cancelled, one finished, one more allowed in the minute


async def test_debounce_collapses_a_burst_into_one_run(client, db, monkeypatch):
    ticket, cid, contact, _, _, _ = await _chat_owned(client, db)
    monkeypatch.setattr(copilot, "DEBOUNCE_S", 0.15)
    llm = _route([SAY])
    for _ in range(4):
        copilot.on_utterance(app, cid)  # not human-owned yet: the run ends at once
    await _idle(cid)
    assert llm.copilot_calls == 0
    async with _as(contact) as c:
        await c.post(f"/api/tickets/{ticket.id}/takeover")
        for _ in range(3):
            copilot.on_utterance(app, cid)
        await _settle(cid)
        await _idle(cid)
    assert llm.copilot_calls == 1


async def test_actions_record_applied_items_that_survive_a_reload(client, db, no_debounce):
    ticket, cid, contact, other, boss, maint = await _chat_owned(client, db)
    llm = _route([PING, TASK, BAD_TEAM], [SAY, FACT])
    async with _as(contact) as c:
        await c.post(f"/api/tickets/{ticket.id}/takeover")
        shown = await _settle(cid)
        await _idle(cid)
        by_title = {w["title"]: w for w in shown}
        assert by_title["Ping nobody"]["action"] is None

        base = f"/api/tickets/{ticket.id}/copilot"
        r = await c.post(f"{base}/actions/{by_title['Ask maintenance']['id']}")
        assert r.status_code == 200, r.text
        assert r.json()["result"] == "Pinged 1 maintenance staff"
        r = await c.post(f"{base}/actions/{by_title['Book a plumber']['id']}")
        assert r.status_code == 200, r.text
        assert r.json()["result"] == "Created a task for maintenance"
        assert (await c.post(f"{base}/actions/nope")).status_code == 404
        # a widget without an action cannot be run
        assert (await c.post(f"{base}/actions/{by_title['Ping nobody']['id']}")).status_code == 404

        # the next turn brings a new set; none of the old one is kept
        copilot.on_utterance(app, cid)
        shown = await _settle(cid, titles=["Offer a time", "Boiler is old"])
        await _idle(cid)
        by_title = {w["title"]: w for w in shown}
        r = await c.post(
            f"{base}/widgets/{by_title['Offer a time']['id']}/resolve", json={"outcome": "sent"}
        )
        assert r.status_code == 200, r.text
        r = await c.post(
            f"{base}/widgets/{by_title['Boiler is old']['id']}/resolve",
            json={"outcome": "dismissed"},
        )
        assert r.status_code == 200, r.text
        state = r.json()
        assert state["widgets"] == []  # what was acted on or dismissed leaves the set
        assert [(a["label"], a["outcome"]) for a in state["applied"]] == [
            ("Offer a time", "sent"),
            ("Add task", "applied"),
            ("Ping maintenance", "applied"),
        ]
        assert state["applied"][2]["result"] == "Pinged 1 maintenance staff"
        assert state["applied"][0]["result"] == "A plumber can come at 4 pm."
        assert state["applied"][2]["by_name"] == contact.name
        assert (
            await c.post(
                f"{base}/widgets/{by_title['Offer a time']['id']}/resolve",
                json={"outcome": "said"},
            )
        ).status_code == 404

        # a reload (new process memory): the widgets are gone, what was done stays
        app.state.copilot_lanes = {}
        again = (await c.get(base)).json()
        assert again["widgets"] == []
        assert [(a["label"], a["outcome"]) for a in again["applied"]] == [
            ("Offer a time", "sent"),
            ("Add task", "applied"),
            ("Ping maintenance", "applied"),
        ]

    events = (
        (
            await db.execute(
                select(TicketEventRow).where(
                    TicketEventRow.ticket_id == ticket.id, TicketEventRow.cause.like("%copilot%")
                )
            )
        )
        .scalars()
        .all()
    )
    assert not any("Boiler is old" in e.cause for e in events)  # dismissed is not recorded
    pings = (
        (await db.execute(select(Notification).where(Notification.user_id == maint.id)))
        .scalars()
        .all()
    )
    assert [n.kind for n in pings] == ["call_follow_up"]
    tasks = (
        (await db.execute(select(TaskRow).where(TaskRow.title == "Book plumber for hot water")))
        .scalars()
        .all()
    )
    assert [(t.ticket_id, t.team) for t in tasks] == [(ticket.id, "maintenance")]
    assert llm.copilot_calls == 2


async def test_said_is_recorded_for_a_voice_widget(client, db, no_debounce):
    ticket, cid, contact, _, _, _ = await _chat_owned(client, db)
    _route([SAY])
    async with _as(contact) as c:
        await c.post(f"/api/tickets/{ticket.id}/takeover")
        [widget] = await _settle(cid)
        r = await c.post(
            f"/api/tickets/{ticket.id}/copilot/widgets/{widget['id']}/resolve",
            json={"outcome": "said"},
        )
        assert r.status_code == 200, r.text
        assert [(a["label"], a["outcome"]) for a in r.json()["applied"]] == [
            ("Offer a time", "said")
        ]
        assert r.json()["widgets"] == []


async def test_only_the_owner_acts_and_a_manager_reads(client, db, no_debounce):
    ticket, cid, contact, other, boss, _ = await _chat_owned(client, db)
    _route([PING])
    async with _as(contact) as c:
        await c.post(f"/api/tickets/{ticket.id}/takeover")
        [widget] = await _settle(cid)
        await _idle(cid)

    base = f"/api/tickets/{ticket.id}/copilot"
    async with _as(boss) as c:
        r = await c.get(base)
        assert r.status_code == 200, r.text
        assert [w["id"] for w in r.json()["widgets"]] == [widget["id"]]
        assert (await c.post(f"{base}/actions/{widget['id']}")).status_code == 403
        r = await c.post(f"{base}/widgets/{widget['id']}/resolve", json={"outcome": "dismissed"})
        assert r.status_code == 403
    async with _as(other) as c:  # not the guest contact: the ticket is not theirs at all
        assert (await c.get(base)).status_code == 404
        assert (await c.post(f"{base}/actions/{widget['id']}")).status_code == 404

    # the manager takes the conversation over: the guest contact may no longer read or act
    async with _as(boss) as c:
        assert (await c.post(f"/api/tickets/{ticket.id}/takeover")).status_code == 409
    async with _as(contact) as c:
        r = await c.post(f"/api/tickets/{ticket.id}/hand-back", json={"note": ""})
        assert r.status_code == 200, r.text
    async with _as(boss) as c:
        assert (await c.post(f"/api/tickets/{ticket.id}/takeover")).status_code == 200
    async with _as(contact) as c:
        assert (await c.get(base)).status_code == 403
        assert (await c.post(f"{base}/actions/{widget['id']}")).status_code == 403

    assert (await client.get(base)).status_code == 401  # a guest is never staff


async def test_hand_back_clears_the_widgets_and_tells_the_console(client, db, no_debounce):
    ticket, cid, contact, _, _, _ = await _chat_owned(client, db)
    _route([SAY])
    staff_sub = app.state.hub.subscribe([staff_conversation_topic(cid)])
    async with _as(contact) as c:
        await c.post(f"/api/tickets/{ticket.id}/takeover")
        await _settle(cid)
        await _idle(cid)
        r = await c.post(f"/api/tickets/{ticket.id}/hand-back", json={"note": ""})
        assert r.status_code == 200, r.text
        state = (await c.get(f"/api/tickets/{ticket.id}/copilot")).json()
    assert state["widgets"] == []
    events = await _events(staff_sub)
    assert [w["title"] for w in events[-1]["widgets"]] == []
    conversation = await db.get(Conversation, cid)
    await db.refresh(conversation)
    assert conversation.owner == ConversationOwner.agent


async def test_a_voice_call_run_carries_the_call_id(client, db, no_debounce):
    ticket, call_id, _, other, _ = await _claimed_call(client, db)
    _route([SAY])
    assert ticket.conversation_id is not None
    staff_sub = app.state.hub.subscribe([staff_conversation_topic(ticket.conversation_id)])
    copilot.on_utterance(app, ticket.conversation_id)
    await _settle(ticket.conversation_id)
    await _idle(ticket.conversation_id)
    [event] = await _events(staff_sub)
    assert event["call_id"] == call_id
    async with _as(other) as c:
        r = await c.get(f"/api/tickets/{ticket.id}/copilot")
        assert r.status_code == 200, r.text
        assert [w["title"] for w in r.json()["widgets"]] == ["Offer a time"]


async def test_the_old_suggestions_and_call_copilot_routes_are_gone(client, db):
    ticket, cid, contact, _, _, _ = await _chat_owned(client, db)
    paths = app.openapi()["paths"]
    assert [p for p in paths if "suggest" in p] == []
    assert not any(p.startswith("/api/calls/{call_id}/copilot") for p in paths)
    schemas = app.openapi()["components"]["schemas"]
    assert [s for s in schemas if "Suggestion" in s] == []
    async with _as(contact) as c:
        assert (await c.get(f"/api/tickets/{ticket.id}/suggestions")).status_code == 404
        assert (await c.get(f"/api/calls/{uuid.uuid4()}/copilot")).status_code == 404
        await c.post(f"/api/tickets/{ticket.id}/takeover")
        detail = (await c.get(f"/api/tickets/{ticket.id}/conversation")).json()
        assert "suggestion" not in detail


async def test_applied_order_does_not_depend_on_the_clock(client, db, no_debounce):
    """A frozen clock gives every event the same `at`: newest first follows insert order."""
    ticket, cid, contact, _, _, _ = await _chat_owned(client, db)
    _route([SAY, FACT])
    app.state.clock = type(
        "Frozen", (), {"now": staticmethod(lambda: datetime(2020, 1, 1, tzinfo=UTC))}
    )()
    async with _as(contact) as c:
        await c.post(f"/api/tickets/{ticket.id}/takeover")
        shown = await _settle(cid)
        await _idle(cid)
        base = f"/api/tickets/{ticket.id}/copilot"
        applied: list[dict] = []
        for widget in shown:
            r = await c.post(f"{base}/widgets/{widget['id']}/resolve", json={"outcome": "said"})
            assert r.status_code == 200, r.text
            applied = r.json()["applied"]
        # the second `said` is the newest, whatever the timestamps say
        labels = [a["label"] for a in applied]
        assert labels == ["Boiler is old", "Offer a time"]
        assert len({a["at"] for a in applied}) == 1
        assert [a["label"] for a in (await c.get(base)).json()["applied"]] == labels
