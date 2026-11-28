import pytest
from sqlalchemy import select

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db.models import Reservation
from app.main import app
from app.use_cases.guest_links import issue_guest_link

RSV = "rsv-3eeb36b503f1"


@pytest.fixture
async def guest_session(client, db):
    await import_arbio(db, load_arbio("data/arbio"))
    url = await issue_guest_link(db, RSV, None)
    token = url.rsplit("/g/", 1)[1]
    await db.commit()
    r = await client.post("/api/auth/guest/exchange", json={"token": token})
    assert r.status_code == 200
    return r


def decision(**overrides):
    base = {
        "reply": "Sorry about that, I have told the team.",
        "category": "new_issue",
        "case_type_id": "no_heating_hot_water",
        "summary": "No hot water",
        "what": "Hot water is off.",
        "why": "Guest cannot shower.",
        "answered": True,
    }
    return {**base, **overrides}


async def test_conversation_requires_guest_cookie(client):
    r = await client.get("/api/guest/conversation")
    assert r.status_code == 401


async def test_conversation_starts_empty_with_reservation(client, guest_session):
    r = await client.get("/api/guest/conversation")
    assert r.status_code == 200
    body = r.json()
    assert body["messages"] == []
    assert body["conversation_id"]
    assert body["reservation"]["unit_name"]
    assert body["reservation"]["language"]


async def test_send_message_returns_reply_and_persists_both(client, guest_session):
    app.state.llm.outcomes = [decision()]
    r = await client.post("/api/guest/messages", json={"text": "No hot water since morning"})
    assert r.status_code == 200
    body = r.json()
    assert body["message"]["role"] == "guest"
    assert body["message"]["text"] == "No hot water since morning"
    assert body["reply"]["role"] == "agent"
    assert body["reply"]["text"] == "Sorry about that, I have told the team."

    conv = (await client.get("/api/guest/conversation")).json()
    assert [m["role"] for m in conv["messages"]] == ["guest", "agent"]
    assert [m["id"] for m in conv["messages"]] == [body["message"]["id"], body["reply"]["id"]]


async def test_empty_message_is_rejected(client, guest_session):
    r = await client.post("/api/guest/messages", json={"text": "   "})
    assert r.status_code == 422


async def _other_reservation_id(db) -> str:
    return (
        await db.execute(
            select(Reservation.id).where(Reservation.id != RSV).order_by(Reservation.id).limit(1)
        )
    ).scalar_one()


async def test_guest_sees_only_own_conversation(client, guest_session, db):
    app.state.llm.outcomes = [decision()]
    await client.post("/api/guest/messages", json={"text": "No hot water since morning"})
    mine = (await client.get("/api/guest/conversation")).json()
    assert mine["messages"][0]["text"] == "No hot water since morning"

    other_rsv = await _other_reservation_id(db)
    other_url = await issue_guest_link(db, other_rsv, None)
    await db.commit()
    client.cookies.delete("arbiter_guest")
    r = await client.post("/api/auth/guest/exchange", json={"token": other_url.rsplit("/g/", 1)[1]})
    assert r.status_code == 200

    theirs = (await client.get("/api/guest/conversation")).json()
    assert theirs["conversation_id"] != mine["conversation_id"]
    assert theirs["messages"] == []


@pytest.mark.parametrize("path", ["/api/tickets", "/api/playbook"])
async def test_guest_cookie_cannot_reach_staff_routes(client, guest_session, path):
    assert (await client.get(path)).status_code == 401
