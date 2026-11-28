import pytest

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db.models import User
from app.auth.passwords import hash_password
from app.domain.auth import Role
from app.use_cases.handle_guest_message import handle_guest_message
from tests.fakes import FakeLLM

RSV = "rsv-3eeb36b503f1"
PASSWORD = "correct horse battery"


@pytest.fixture
async def marco(db):
    await import_arbio(db, load_arbio("data/arbio"))
    user = User(
        email="marco@arbiter.test",
        name="Marco",
        role=Role.specialist,
        team="guest_comms",
        password_hash=hash_password(PASSWORD),
    )
    db.add(user)
    await db.commit()
    return user


async def test_tickets_require_staff_cookie(client):
    assert (await client.get("/api/tickets")).status_code == 401
    detail = "/api/tickets/00000000-0000-0000-0000-000000000000"
    assert (await client.get(detail)).status_code == 401


async def test_board_lists_case_with_what_why_and_usage(client, db, marco, playbook, now):
    llm = FakeLLM(
        [
            {
                "reply": "We are on it.",
                "category": "new_issue",
                "case_type_id": "no_heating_hot_water",
                "summary": "No hot water",
                "what": "Hot water is off.",
                "why": "Guest cannot shower.",
                "answered": True,
            }
        ]
    )
    result = await handle_guest_message(
        db, llm=llm, playbook=playbook, reservation_id=RSV, text="No hot water", now=now
    )
    await db.commit()

    login = await client.post("/api/auth/login", json={"email": marco.email, "password": PASSWORD})
    assert login.status_code == 200

    board = await client.get("/api/tickets")
    assert board.status_code == 200
    rows = board.json()
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == str(result.ticket_ids[0])
    assert row["unit_names"] and row["guest_names"]
    assert row["task_counts"]["open"] >= 1
    assert "Guest:" in row["owner_line"]

    detail = await client.get(f"/api/tickets/{row['id']}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["what"] == "Hot water is off."
    assert body["why"] == "Guest cannot shower."
    assert body["tasks"] and body["tasks"][0]["seq"] == 1
    assert body["llm"] == {
        "calls": 1,
        "input_tokens": 120,
        "output_tokens": 30,
        "latency_ms_total": 7,
        "cost_usd": None,
    }
    assert any(e["kind"] == "agent_turn" for e in body["events"])


async def test_unknown_ticket_is_404(client, marco):
    await client.post("/api/auth/login", json={"email": marco.email, "password": PASSWORD})
    r = await client.get("/api/tickets/00000000-0000-0000-0000-000000000000")
    assert r.status_code == 404


async def test_field_role_is_refused_the_board_and_detail(client, db, marco):
    field = User(
        email="tech@arbiter.test",
        name="Tech",
        role=Role.field,
        team="maintenance",
        password_hash=hash_password(PASSWORD),
    )
    db.add(field)
    await db.commit()
    login = await client.post("/api/auth/login", json={"email": field.email, "password": PASSWORD})
    assert login.status_code == 200
    assert (await client.get("/api/tickets")).status_code == 403
    detail = "/api/tickets/00000000-0000-0000-0000-000000000000"
    assert (await client.get(detail)).status_code == 403
