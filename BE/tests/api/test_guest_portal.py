import uuid

import pytest
from sqlalchemy import select

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db.models import Reservation, Ticket
from app.domain.enums import TicketStatus
from app.main import app
from app.use_cases.guest_links import issue_guest_link
from app.use_cases.handle_guest_message import handle_guest_message
from tests.fakes import FakeLLM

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


async def test_guest_gets_not_found_on_another_guests_request(
    client, db, guest_session, playbook, now
):
    other = (
        await db.execute(
            select(Reservation.id).where(Reservation.id != RSV).order_by(Reservation.id).limit(1)
        )
    ).scalar_one()
    foreign = await handle_guest_message(
        db,
        llm=FakeLLM([decision(case_type_id="pests", summary="Pests")]),
        playbook=playbook,
        reservation_id=other,
        text="Ants in the kitchen",
        now=now,
    )
    assert foreign.ticket_id is not None

    thread = await client.get(f"/api/guest/tickets/{foreign.ticket_id}")
    assert thread.status_code == 404
    sent = await client.post(
        f"/api/guest/tickets/{foreign.ticket_id}/messages", json={"text": "Hello?"}
    )
    assert sent.status_code == 404
    assert (await client.get("/api/guest/tickets")).json() == []


async def test_ticket_list_shows_guest_title_and_mapped_status(client, db, guest_session):
    app.state.llm.outcomes = [decision(title="Hot water off")]
    created = await client.post("/api/guest/requests", json={"text": "No hot water since morning"})
    assert created.status_code == 200
    ticket_id = uuid.UUID(created.json()["ticket_id"])

    ticket = await db.get(Ticket, ticket_id)
    assert ticket is not None
    ticket.status = TicketStatus.waiting
    await db.commit()
    waiting = (await client.get("/api/guest/tickets")).json()
    assert [(t["title"], t["status"]) for t in waiting] == [("Hot water off", "waiting")]

    ticket.status = TicketStatus.resolved
    await db.commit()
    resolved = (await client.get("/api/guest/tickets")).json()
    assert [(t["title"], t["status"]) for t in resolved] == [("Hot water off", "resolved")]
