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


async def test_guest_routes_require_guest_cookie(client):
    assert (await client.get("/api/guest/tickets")).status_code == 401
    assert (await client.post("/api/guest/requests", json={"text": "hi"})).status_code == 401


async def test_ticket_list_starts_empty(client, guest_session):
    r = await client.get("/api/guest/tickets")
    assert r.status_code == 200
    assert r.json() == []


async def test_request_replies_and_opens_a_titled_ticket(client, guest_session):
    app.state.llm.outcomes = [decision(title="Hot water off")]
    r = await client.post("/api/guest/requests", json={"text": "No hot water since morning"})
    assert r.status_code == 200
    body = r.json()
    assert body["message"]["role"] == "guest"
    assert body["message"]["text"] == "No hot water since morning"
    assert body["reply"]["role"] == "agent"
    assert body["reply"]["text"] == "Sorry about that, I have told the team."
    assert body["ticket_id"]

    listed = (await client.get("/api/guest/tickets")).json()
    assert [t["id"] for t in listed] == [body["ticket_id"]]
    assert listed[0]["title"] == "Hot water off"

    thread = (await client.get(f"/api/guest/tickets/{body['ticket_id']}")).json()
    assert thread["conversation_id"] == body["conversation_id"]
    assert [m["id"] for m in thread["messages"]] == [body["message"]["id"], body["reply"]["id"]]


async def test_thread_follow_up_is_a_message_on_that_ticket(client, guest_session):
    app.state.llm.outcomes = [decision()]
    first = (
        await client.post("/api/guest/requests", json={"text": "No hot water since morning"})
    ).json()

    app.state.llm.outcomes = [decision(category="question", case_type_id="", answered=True)]
    r = await client.post(
        f"/api/guest/tickets/{first['ticket_id']}/messages", json={"text": "Still cold"}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ticket_id"] == first["ticket_id"]
    assert body["merged"] is False
    assert body["split_ticket_ids"] == []

    thread = (await client.get(f"/api/guest/tickets/{first['ticket_id']}")).json()
    assert [m["text"] for m in thread["messages"]][-2:] == [
        "Still cold",
        "Sorry about that, I have told the team.",
    ]


async def test_unanswered_draft_stays_unlisted_until_it_becomes_a_request(client, guest_session):
    app.state.llm.outcomes = [decision(category="question", case_type_id="", answered=True)]
    first = (
        await client.post("/api/guest/requests", json={"text": "Where is the key box?"})
    ).json()
    assert first["ticket_id"] is None
    assert (await client.get("/api/guest/tickets")).json() == []

    app.state.llm.outcomes = [decision()]
    second = await client.post(
        "/api/guest/requests",
        json={
            "text": "No hot water since morning",
            "draft_conversation_id": first["conversation_id"],
        },
    )
    assert second.status_code == 200
    assert second.json()["conversation_id"] == first["conversation_id"]
    assert second.json()["ticket_id"] is not None


async def test_empty_request_is_rejected(client, guest_session):
    r = await client.post("/api/guest/requests", json={"text": "   "})
    assert r.status_code == 422


async def _other_reservation_id(db) -> str:
    return (
        await db.execute(
            select(Reservation.id).where(Reservation.id != RSV).order_by(Reservation.id).limit(1)
        )
    ).scalar_one()


async def test_guest_sees_only_own_tickets(client, guest_session, db):
    app.state.llm.outcomes = [decision()]
    mine = (
        await client.post("/api/guest/requests", json={"text": "No hot water since morning"})
    ).json()

    other_rsv = await _other_reservation_id(db)
    other_url = await issue_guest_link(db, other_rsv, None)
    await db.commit()
    client.cookies.delete("arbiter_guest")
    r = await client.post("/api/auth/guest/exchange", json={"token": other_url.rsplit("/g/", 1)[1]})
    assert r.status_code == 200

    assert (await client.get("/api/guest/tickets")).json() == []
    r = await client.get(f"/api/guest/tickets/{mine['ticket_id']}")
    assert r.status_code == 404
    assert r.json()["detail"] == "Request not found"


@pytest.mark.parametrize("path", ["/api/tickets", "/api/playbook"])
async def test_guest_cookie_cannot_reach_staff_routes(client, guest_session, path):
    assert (await client.get(path)).status_code == 401
