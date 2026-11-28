import uuid

import sqlalchemy as sa

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.arbio_people import staff_from_people
from app.adapters.db.models import Reservation, TaskRow, Ticket, User
from app.auth.passwords import hash_password
from app.cli import apply_staff
from app.domain.enums import TaskStatus
from app.use_cases.guest_links import issue_guest_link

RSV = "rsv-3eeb36b503f1"
PASS = "test-staff-password"
EMAIL = "lena.hartmann@arbio.example"
WINDOW = {"from": "2026-12-01", "to": "2026-12-05"}


async def test_hold_lifecycle_and_availability(client, db):
    ds = load_arbio("data/arbio")
    await import_arbio(db, ds)
    await apply_staff(db, staff_from_people(ds.people), hash_password(PASS))
    url = await issue_guest_link(db, RSV, None)
    await db.commit()
    token = url.rsplit("/g/", 1)[1]

    # A guest message creates a ticket for the reservation's unit
    assert (await client.post("/api/auth/guest/exchange", json={"token": token})).status_code == 200
    msg = await client.post(
        "/api/guest/messages", json={"text": "I have chest pain and can't breathe"}
    )
    assert msg.status_code == 200
    ticket_id = (await db.execute(sa.select(Ticket.id))).scalars().first()
    unit_id = (
        await db.execute(sa.select(Reservation.unit_id).where(Reservation.id == RSV))
    ).scalar_one()

    # Lena may release holds: give her the property team (test setup only)
    await db.execute(sa.update(User).where(User.email == EMAIL).values(team="property_management"))
    await db.commit()
    login = await client.post("/api/auth/login", json={"email": EMAIL, "password": PASS})
    assert login.status_code == 200

    body = {"ticket_id": str(ticket_id), "unit_id": unit_id, "kind": "safety", "reason": "Leak"}
    placed = await client.post("/api/unit-holds", json=body)
    assert placed.status_code == 201, placed.text
    hold = placed.json()
    assert hold["status"] == "active" and hold["placed_by"] == "human"
    assert (await client.post("/api/unit-holds", json=body)).status_code == 409

    avail = await client.get(f"/api/units/{unit_id}/availability", params=WINDOW)
    assert avail.status_code == 200
    assert avail.json()["held"] is True and avail.json()["offerable"] is False

    bad_window = await client.get(
        f"/api/units/{unit_id}/availability", params={"from": "2026-12-05", "to": "2026-12-01"}
    )
    assert bad_window.status_code == 422

    proposed = await client.post(f"/api/unit-holds/{hold['id']}/propose-release")
    assert proposed.status_code == 200
    assert proposed.json()["status"] == "release_proposed"

    blank = await client.post(f"/api/unit-holds/{hold['id']}/release", json={"note": "   "})
    assert blank.status_code == 422

    if hold["task_id"] is not None:
        early = await client.post(
            f"/api/unit-holds/{hold['id']}/release", json={"note": "too early"}
        )
        assert early.status_code == 409
        await db.execute(
            sa.update(TaskRow)
            .where(TaskRow.id == uuid.UUID(hold["task_id"]))
            .values(status=TaskStatus.done)
        )
        await db.commit()

    released = await client.post(
        f"/api/unit-holds/{hold['id']}/release", json={"note": "Leak fixed, unit dry"}
    )
    assert released.status_code == 200, released.text
    assert released.json()["status"] == "released"
    assert released.json()["release_note"] == "Leak fixed, unit dry"

    assert (await client.get("/api/unit-holds", params={"status": "active"})).json() == []
    free = await client.get(f"/api/units/{unit_id}/availability", params=WINDOW)
    assert free.json()["held"] is False
