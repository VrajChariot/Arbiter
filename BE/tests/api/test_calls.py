import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.adapters.db.models import Call, Conversation, Message, Reservation, TaskRow, Ticket, User
from app.agent.texts import (
    CALL_BRIDGE_REPLY,
    CALL_NOBODY_FREE_REPLY,
    CALL_STILL_CONNECTING_REPLY,
)
from app.domain.auth import Role
from app.domain.enums import TaskKind
from app.main import app
from app.ports.llm import LLMError
from app.use_cases import calls
from app.use_cases.guest_links import issue_guest_link
from tests.api.test_guest import RSV, decision, guest_session  # noqa: F401
from tests.api.test_ticket_access import _login, _user

pytestmark = pytest.mark.usefixtures("guest_session")


@asynccontextmanager
async def _as(user: User) -> AsyncGenerator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        await _login(c, user.email)
        yield c


@asynccontextmanager
async def _other_guest(db) -> AsyncGenerator[AsyncClient]:
    other_rsv = (
        await db.execute(
            select(Reservation.id).where(Reservation.id != RSV).order_by(Reservation.id).limit(1)
        )
    ).scalar_one()
    url = await issue_guest_link(db, other_rsv, None)
    await db.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post("/api/auth/guest/exchange", json={"token": url.rsplit("/g/", 1)[1]})
        assert r.status_code == 200, r.text
        yield c


async def _team(db) -> tuple[User, User, User]:
    """Two guest-comms specialists and a manager. Created before the first request so the new
    ticket is assigned to one of the specialists."""
    first = await _user(db, "anna@arbiter.test", "Anna", Role.specialist)
    second = await _user(db, "ben@arbiter.test", "Ben", Role.specialist)
    boss = await _user(db, "jonas@arbiter.test", "Jonas", Role.manager)
    await db.commit()
    return first, second, boss


async def _ticket(client, db) -> Ticket:
    app.state.llm.outcomes = [decision(title="Hot water off")]
    r = await client.post("/api/guest/requests", json={"text": "No hot water since morning"})
    assert r.status_code == 200, r.text
    return await db.get(Ticket, uuid.UUID(r.json()["ticket_id"]))


def _split(ticket: Ticket, a: User, b: User) -> tuple[User, User]:
    """(guest contact, the other specialist)."""
    return (a, b) if ticket.guest_owner_user_id == a.id else (b, a)


async def _start_call(client, ticket: Ticket) -> str:
    r = await client.post(f"/api/guest/tickets/{ticket.id}/call")
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def _voice_turn(client, ticket: Ticket, *, text: str = "It is freezing in here", **overrides):
    app.state.llm.outcomes = [decision(**overrides)]
    r = await client.post(
        f"/api/guest/tickets/{ticket.id}/messages", json={"text": text, "channel": "voice"}
    )
    assert r.status_code == 200, r.text


async def _ringing(client) -> list[dict]:
    r = await client.get("/api/calls/ringing")
    assert r.status_code == 200, r.text
    return r.json()


async def _age(db, call_id: str, seconds: int) -> None:
    """Pretends the call has been ringing for `seconds`, then runs one ring tick."""
    await db.execute(
        sa.text(
            f"UPDATE calls SET needs_human_at = now() - interval '{seconds} seconds' WHERE id = :id"
        ),
        {"id": uuid.UUID(call_id)},
    )
    await db.commit()
    await _tick(db)


async def _tick(db) -> None:
    await calls.ring_tick(db, now=datetime.now(UTC))
    await db.commit()


async def _count_text(db, conversation_id: uuid.UUID | None, text: str) -> int:
    assert conversation_id is not None
    return (
        await db.execute(
            select(sa.func.count())
            .select_from(Message)
            .where(Message.conversation_id == conversation_id, Message.text == text)
        )
    ).scalar_one()


async def _call_row(db, call_id: str) -> Call:
    return (
        await db.execute(
            select(Call)
            .where(Call.id == uuid.UUID(call_id))
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def _fresh(db, obj):
    await db.refresh(obj)
    return obj


async def test_voice_handoff_on_a_live_call_rings_only_the_guest_contact(client, db):
    first, second, _ = await _team(db)
    ticket = await _ticket(client, db)
    contact, other = _split(ticket, first, second)
    call_id = await _start_call(client, ticket)

    await _voice_turn(client, ticket, needs_human=True, handoff_reason="x", answered=False)

    async with _as(contact) as c:
        ringing = await _ringing(c)
    assert len(ringing) == 1
    assert ringing[0]["call_id"] == call_id
    assert ringing[0]["ticket_id"] == str(ticket.id)
    assert ringing[0]["reason"] == "x"

    async with _as(other) as c:
        assert await _ringing(c) == []


async def _parking_ticket(client, db) -> Ticket:
    """A low-priority case: a routine handoff on it must not ring."""
    app.state.llm.outcomes = [
        decision(case_type_id="parking_request", title="Parking space", answered=False)
    ]
    r = await client.post("/api/guest/requests", json={"text": "Can I park here all week?"})
    assert r.status_code == 200, r.text
    return await db.get(Ticket, uuid.UUID(r.json()["ticket_id"]))


async def _call_state_and_owner(db, call_id: str, ticket: Ticket) -> tuple[str, str]:
    call = await _call_row(db, call_id)
    conversation = await db.get(Conversation, ticket.conversation_id)
    await _fresh(db, conversation)
    return call.state.value, conversation.owner.value


_ROUTINE = {
    "category": "status_update",
    "case_type_id": "parking_request",
    "needs_human": True,
    "handoff_reason": "A colleague confirms the parking space",
    "answered": False,
}


async def test_routine_handoff_on_a_live_call_does_not_ring(client, db):
    first, second, _ = await _team(db)
    ticket = await _parking_ticket(client, db)
    contact, _ = _split(ticket, first, second)
    call_id = await _start_call(client, ticket)

    await _voice_turn(client, ticket, **_ROUTINE)

    async with _as(contact) as c:
        assert await _ringing(c) == []
    assert await _call_state_and_owner(db, call_id, ticket) == ("agent", "agent")
    conversation = await db.get(Conversation, ticket.conversation_id)
    await _fresh(db, conversation)
    # The ticket still reaches a person through the normal attention path.
    assert conversation.attention_reason == "A colleague confirms the parking space"


@pytest.mark.parametrize(
    "overrides",
    [
        {"asked_for_person": True},
        {"escalation_applies": True},
        {"priority_override": "high", "priority_override_reason": "Guest has a small child"},
        {"priority_override": "urgent", "priority_override_reason": "Guest is outside"},
    ],
)
async def test_needed_handoff_on_a_live_call_rings(client, db, overrides):
    first, second, _ = await _team(db)
    ticket = await _parking_ticket(client, db)
    contact, _ = _split(ticket, first, second)
    call_id = await _start_call(client, ticket)

    await _voice_turn(client, ticket, **_ROUTINE, **overrides)

    async with _as(contact) as c:
        assert [r["call_id"] for r in await _ringing(c)] == [call_id]
    assert (await _call_row(db, call_id)).state.value == "needs_human"


async def _draft_voice_request(client, db, **overrides) -> Ticket:
    """A new request said by voice: the ticket exists, the call does not yet."""
    app.state.llm.outcomes = [
        decision(
            case_type_id="parking_request",
            needs_human=True,
            handoff_reason="Guest asked for a person",
            answered=False,
            **overrides,
        )
    ]
    r = await client.post(
        "/api/guest/requests",
        json={"text": "I want to speak to a person please", "channel": "voice"},
    )
    assert r.status_code == 200, r.text
    return await db.get(Ticket, uuid.UUID(r.json()["ticket_id"]))


async def test_person_asked_by_voice_before_the_call_rings_when_the_call_starts(client, db):
    first, second, _ = await _team(db)
    ticket = await _draft_voice_request(client, db, asked_for_person=True)
    contact, _ = _split(ticket, first, second)
    conversation = await db.get(Conversation, ticket.conversation_id)
    await _fresh(db, conversation)
    assert conversation.ring_pending is True

    call_id = await _start_call(client, ticket)

    assert (await _call_row(db, call_id)).state.value == "needs_human"
    async with _as(contact) as c:
        ringing = await _ringing(c)
    assert [(r["call_id"], r["reason"]) for r in ringing] == [(call_id, "Guest asked for a person")]
    await _fresh(db, conversation)
    assert conversation.ring_pending is False


async def test_routine_voice_handoff_before_the_call_does_not_ring(client, db):
    first, second, _ = await _team(db)
    ticket = await _draft_voice_request(client, db)
    contact, _ = _split(ticket, first, second)
    conversation = await db.get(Conversation, ticket.conversation_id)
    await _fresh(db, conversation)
    assert conversation.ring_pending is False

    call_id = await _start_call(client, ticket)

    assert (await _call_row(db, call_id)).state.value == "agent"
    async with _as(contact) as c:
        assert await _ringing(c) == []


async def test_takeover_clears_a_pending_ring(client, db):
    first, second, _ = await _team(db)
    ticket = await _draft_voice_request(client, db, asked_for_person=True)
    contact, _ = _split(ticket, first, second)
    async with _as(contact) as c:
        r = await c.post(f"/api/tickets/{ticket.id}/takeover")
        assert r.status_code == 200, r.text
    conversation = await db.get(Conversation, ticket.conversation_id)
    await _fresh(db, conversation)
    assert conversation.ring_pending is False


async def test_agent_error_on_a_live_call_rings(client, db):
    first, second, _ = await _team(db)
    ticket = await _parking_ticket(client, db)
    contact, _ = _split(ticket, first, second)
    call_id = await _start_call(client, ticket)

    app.state.llm.outcomes = [LLMError("timeout")]
    r = await client.post(
        f"/api/guest/tickets/{ticket.id}/messages",
        json={"text": "Hello? Are you there?", "channel": "voice"},
    )
    assert r.status_code == 200, r.text

    async with _as(contact) as c:
        ringing = await _ringing(c)
    assert [r["call_id"] for r in ringing] == [call_id]
    assert ringing[0]["reason"] == "agent_error"


async def test_ring_widens_at_20s_then_managers_and_callback_at_45s(client, db):
    first, second, boss = await _team(db)
    ticket = await _ticket(client, db)
    _, other = _split(ticket, first, second)
    call_id = await _start_call(client, ticket)
    await _voice_turn(client, ticket, needs_human=True, handoff_reason="x", answered=False)

    await _age(db, call_id, 21)
    async with _as(other) as c:
        assert [r["call_id"] for r in await _ringing(c)] == [call_id]
    assert await _count_text(db, ticket.conversation_id, CALL_STILL_CONNECTING_REPLY["en"]) == 1

    await _age(db, call_id, 46)
    async with _as(boss) as c:
        assert [r["call_id"] for r in await _ringing(c)] == [call_id]
    assert await _count_text(db, ticket.conversation_id, CALL_NOBODY_FREE_REPLY["en"]) == 1
    tasks = (
        (
            await db.execute(
                select(TaskRow).where(
                    TaskRow.ticket_id == ticket.id,
                    TaskRow.kind == TaskKind.guest_contact,
                    TaskRow.title.startswith("Call the guest back"),
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(tasks) == 1

    await _tick(db)
    assert await _count_text(db, ticket.conversation_id, CALL_NOBODY_FREE_REPLY["en"]) == 1
    assert await _count_text(db, ticket.conversation_id, CALL_STILL_CONNECTING_REPLY["en"]) == 1
    tasks_again = (
        (
            await db.execute(
                select(TaskRow).where(
                    TaskRow.ticket_id == ticket.id,
                    TaskRow.kind == TaskKind.guest_contact,
                    TaskRow.title.startswith("Call the guest back"),
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(tasks_again) == 1


async def test_first_claim_wins_second_gets_409(client, db):
    first, second, _ = await _team(db)
    ticket = await _ticket(client, db)
    contact, other = _split(ticket, first, second)
    call_id = await _start_call(client, ticket)
    await _voice_turn(client, ticket, needs_human=True, handoff_reason="x", answered=False)
    await _age(db, call_id, 21)

    async with _as(other) as c:
        r = await c.post(f"/api/calls/{call_id}/claim")
        assert r.status_code == 200, r.text
        assert r.json()["ticket_id"] == str(ticket.id)
    await _fresh(db, ticket)
    conversation = await db.get(Conversation, ticket.conversation_id)
    await _fresh(db, conversation)
    assert ticket.guest_owner_user_id == other.id
    assert conversation.owner_user_id == other.id

    async with _as(contact) as c:
        r = await c.post(f"/api/calls/{call_id}/claim")
    assert r.status_code == 409
    assert r.json()["detail"] == f"{other.name} took it"


async def test_manager_claim_keeps_the_guest_contact(client, db):
    first, second, boss = await _team(db)
    ticket = await _ticket(client, db)
    contact, _ = _split(ticket, first, second)
    call_id = await _start_call(client, ticket)
    await _voice_turn(client, ticket, needs_human=True, handoff_reason="x", answered=False)
    await _age(db, call_id, 46)

    async with _as(boss) as c:
        r = await c.post(f"/api/calls/{call_id}/claim")
    assert r.status_code == 200, r.text
    await _fresh(db, ticket)
    assert ticket.guest_owner_user_id == contact.id


async def test_talk_to_person_rings_and_speaks_the_bridge_line(client, db):
    first, second, _ = await _team(db)
    ticket = await _ticket(client, db)
    contact, _ = _split(ticket, first, second)
    call_id = await _start_call(client, ticket)

    r = await client.post(f"/api/guest/calls/{call_id}/talk-to-person")
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "needs_human"
    assert await _count_text(db, ticket.conversation_id, CALL_BRIDGE_REPLY["en"]) == 1

    r = await client.post(f"/api/guest/calls/{call_id}/talk-to-person")
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "needs_human"
    assert await _count_text(db, ticket.conversation_id, CALL_BRIDGE_REPLY["en"]) == 1

    async with _as(contact) as c:
        ringing = await _ringing(c)
    assert [r["reason"] for r in ringing] == ["guest_asked"]


async def test_two_guard_blocked_voice_turns_ring(client, db):
    first, second, _ = await _team(db)
    ticket = await _ticket(client, db)
    contact, _ = _split(ticket, first, second)
    await _start_call(client, ticket)
    blocked = {"reply": "I will mark this as needs_human for you."}
    clean = {"reply": "The team is on it and will fix the heating."}

    # One blocked turn, then a clean one: the streak resets, nothing rings.
    await _voice_turn(client, ticket, **blocked, answered=False)
    await _voice_turn(client, ticket, **clean, answered=True)
    # A single blocked turn after that is still not two in a row.
    await _voice_turn(client, ticket, **blocked, answered=False)
    async with _as(contact) as c:
        assert await _ringing(c) == []

    # Two consecutive blocked turns ring with the guard reason.
    await _voice_turn(client, ticket, **blocked, answered=False)
    async with _as(contact) as c:
        ringing = await _ringing(c)
    assert [r["reason"] for r in ringing] == ["guard_blocked"]


async def test_not_now_from_everyone_advances_the_stage(client, db):
    first, second, _ = await _team(db)
    ticket = await _ticket(client, db)
    contact, other = _split(ticket, first, second)
    call_id = await _start_call(client, ticket)
    await _voice_turn(client, ticket, needs_human=True, handoff_reason="x", answered=False)

    async with _as(contact) as c:
        r = await c.post(f"/api/calls/{call_id}/decline")
        assert r.status_code == 204, r.text

    call = await _call_row(db, call_id)
    assert call.ring_stage == 1
    assert await _count_text(db, ticket.conversation_id, CALL_STILL_CONNECTING_REPLY["en"]) == 1
    async with _as(other) as c:
        assert [r["call_id"] for r in await _ringing(c)] == [call_id]


async def test_hand_back_returns_the_call_to_the_agent(client, db):
    first, second, _ = await _team(db)
    ticket = await _ticket(client, db)
    contact, _ = _split(ticket, first, second)
    call_id = await _start_call(client, ticket)
    await _voice_turn(client, ticket, needs_human=True, handoff_reason="x", answered=False)

    async with _as(contact) as c:
        r = await c.post(f"/api/calls/{call_id}/claim")
        assert r.status_code == 200, r.text
        r = await c.post(f"/api/tickets/{ticket.id}/hand-back", json={"note": "All sorted"})
        assert r.status_code == 200, r.text

    thread = (await client.get(f"/api/guest/tickets/{ticket.id}")).json()
    assert thread["call"]["id"] == call_id
    assert thread["call"]["state"] == "agent"
    assert thread["call"]["person_name"] is None


async def test_guest_cannot_touch_another_stays_call(client, db):
    await _team(db)
    ticket = await _ticket(client, db)
    call_id = await _start_call(client, ticket)

    async with _other_guest(db) as other:
        r = await other.post(f"/api/guest/calls/{call_id}/talk-to-person")
        assert r.status_code == 404
        r = await other.post(f"/api/guest/calls/{call_id}/end")
        assert r.status_code == 404

    call = await _call_row(db, call_id)
    assert call.state == "agent"
    assert call.ended_at is None
