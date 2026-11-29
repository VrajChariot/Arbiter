import uuid

import pytest

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.arbio_people import staff_from_people
from app.adapters.db.models import Ticket, User
from app.auth.passwords import hash_password
from app.cli import apply_staff
from app.use_cases.guest_links import issue_guest_link

RSV = "rsv-3eeb36b503f1"
PASS = "test-staff-password"


@pytest.fixture
async def env(client, db):
    ds = load_arbio("data/arbio")
    await import_arbio(db, ds)
    await apply_staff(db, staff_from_people(ds.people), hash_password(PASS))
    url = await issue_guest_link(db, RSV, None)
    await db.commit()
    return url.rsplit("/g/", 1)[1]


async def test_emergency_creates_staff_notification_and_mark_read(client, db, env):
    # Guest triggers emergency
    r = await client.post("/api/auth/guest/exchange", json={"token": env})
    assert r.status_code == 200
    msg = await client.post(
        "/api/guest/requests", json={"text": "I have chest pain and can't breathe"}
    )
    assert msg.status_code == 200
    body = msg.json()
    assert len(body["cases"]) == 1
    assert body["cases"][0]["status"] == "open"
    assert "property_management" not in body["cases"][0]["next_step"]

    # The ticket's guest contact logs in and reads their notifications
    owner = await db.get(
        User, (await db.get(Ticket, uuid.UUID(body["cases"][0]["id"]))).guest_owner_user_id
    )
    login = await client.post(
        "/api/auth/login",
        json={"email": owner.email, "password": PASS},
    )
    assert login.status_code == 200

    all_items = (await client.get("/api/notifications")).json()
    assert sorted(n["kind"] for n in all_items) == ["emergency", "ticket_assigned"]
    items = [n for n in all_items if n["kind"] == "emergency"]
    assert items[0]["read_at"] is None

    read = await client.post(f"/api/notifications/{items[0]['id']}/read")
    assert read.status_code == 200
    assert read.json()["read_at"] is not None

    # A manager gets the emergency too, but cannot mark the owner's notification read (404)
    login2 = await client.post(
        "/api/auth/login",
        json={"email": "jonas.albrecht@arbio.example", "password": PASS},
    )
    assert login2.status_code == 200
    other_items = (await client.get("/api/notifications")).json()
    assert len(other_items) == 1
    forbidden_read = await client.post(f"/api/notifications/{items[0]['id']}/read")
    assert forbidden_read.status_code == 404

    ticket_id = body["cases"][0]["id"]
    detail = (await client.get(f"/api/tickets/{ticket_id}")).json()
    assert detail["handoff_card"] is not None
    assert "112" in detail["handoff_card"]["tried"]
