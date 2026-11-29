import uuid
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db.models import Ticket, TicketEventRow, User
from app.adapters.db.ticket_store import PostgresTicketStore
from app.auth.passwords import hash_password
from app.domain.auth import Role
from app.domain.enums import EventActor, TaskStatus, TicketEventKind, TicketStatus
from app.domain.tasks import lead_task
from app.use_cases.handle_guest_message import handle_guest_message
from tests.fakes import FakeLLM

RSV = "rsv-3eeb36b503f1"
PASSWORD = "correct horse battery"

LLM_SCRIPT: list[dict[str, Any] | Exception] = [
    {
        "reply": "We are on it.",
        "category": "new_issue",
        "case_type_id": "wifi_internet",
        "summary": "No hot water",
        "what": "Hot water is off.",
        "why": "Guest cannot shower.",
        "answered": True,
    }
]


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


@pytest.fixture
async def case(db, client, marco, playbook, now):
    await handle_guest_message(
        db,
        llm=FakeLLM(LLM_SCRIPT),
        playbook=playbook,
        reservation_id=RSV,
        text="No hot water",
        now=now,
    )
    await db.commit()
    login = await client.post("/api/auth/login", json={"email": marco.email, "password": PASSWORD})
    assert login.status_code == 200
    ticket = (await db.execute(sa.select(Ticket).where(Ticket.parent_id.is_(None)))).scalars().one()
    loaded = await PostgresTicketStore(db).get_case(ticket.id)
    assert loaded is not None
    lead = lead_task(loaded)
    assert lead is not None
    return ticket, lead


def _url(ticket, task) -> str:
    return f"/api/tickets/{ticket.id}/tasks/{task.id}"


def _task(body: dict, task) -> dict:
    return next(t for t in body["tasks"] if t["id"] == str(task.id))


async def test_note_only_keeps_task_open_and_shows_last_note(client, db, marco, case):
    ticket, lead = case
    before, ticket_id, marco_id = lead.status, ticket.id, marco.id
    r = await client.patch(_url(ticket, lead), json={"note": "Owner will call back"})
    assert r.status_code == 200, r.text
    task = _task(r.json(), lead)
    assert task["last_note"] == "Owner will call back"
    assert task["status"] == before.value

    db.expire_all()
    event = (
        (
            await db.execute(
                sa.select(TicketEventRow)
                .where(TicketEventRow.ticket_id == ticket_id, TicketEventRow.task_id == lead.id)
                .order_by(TicketEventRow.seq.desc())
            )
        )
        .scalars()
        .first()
    )
    assert event is not None
    assert event.kind is TicketEventKind.task_updated
    assert event.actor is EventActor.human and event.actor_user_id == marco_id
    assert event.cause == "Owner will call back"
    assert event.data["note"] == "Owner will call back"


async def test_done_with_note_writes_task_done_event(client, db, case):
    ticket, lead = case
    r = await client.patch(_url(ticket, lead), json={"status": "done", "note": "Owner says fixed"})
    assert r.status_code == 200, r.text
    task = _task(r.json(), lead)
    assert task["status"] == TaskStatus.done.value
    assert task["last_note"] == "Owner says fixed"
    kinds = [e["kind"] for e in r.json()["events"]]
    assert TicketEventKind.task_done.value in kinds


async def test_reopen_after_done(client, case):
    ticket, lead = case
    done = await client.patch(_url(ticket, lead), json={"status": "done", "note": "First try"})
    assert done.status_code == 200
    r = await client.patch(_url(ticket, lead), json={"status": "in_progress"})
    assert r.status_code == 200, r.text
    task = _task(r.json(), lead)
    assert task["status"] == TaskStatus.in_progress.value
    assert task["last_note"] == "First try"
    assert r.json()["status"] == TicketStatus.in_progress.value
    assert TicketEventKind.reopened.value in [e["kind"] for e in r.json()["events"]]


async def test_status_and_due_follow_the_task(client, case, now):
    ticket, lead = case
    due = (now + timedelta(days=1)).isoformat()
    r = await client.patch(_url(ticket, lead), json={"status": "waiting", "due_at": due})
    assert r.status_code == 200, r.text
    assert _task(r.json(), lead)["due_at"] is not None
    started = await client.patch(_url(ticket, lead), json={"status": "in_progress"})
    assert started.json()["status"] == TicketStatus.in_progress.value
    changes = [e for e in started.json()["events"] if e["kind"] == "status_changed"]
    assert changes


async def test_assignee_change_is_audited(client, db, case):
    ticket, lead = case
    tech = User(email="tech@arbiter.test", name="Tech", role=Role.field, team=lead.team)
    db.add(tech)
    await db.commit()
    r = await client.patch(_url(ticket, lead), json={"assignee_user_id": str(tech.id)})
    assert r.status_code == 200, r.text
    assert _task(r.json(), lead)["assignee_name"] == "Tech"
    outsider = User(email="out@arbiter.test", name="Out", role=Role.field, team="nobody")
    db.add(outsider)
    await db.commit()
    bad = await client.patch(_url(ticket, lead), json={"assignee_user_id": str(outsider.id)})
    assert bad.status_code == 422


async def test_empty_patch_is_422(client, case):
    ticket, lead = case
    assert (await client.patch(_url(ticket, lead), json={})).status_code == 422


async def test_field_user_is_refused(client, db, case):
    ticket, lead = case
    field = User(
        email="tech2@arbiter.test",
        name="Tech",
        role=Role.field,
        team="maintenance",
        password_hash=hash_password(PASSWORD),
    )
    db.add(field)
    await db.commit()
    await client.post("/api/auth/login", json={"email": field.email, "password": PASSWORD})
    r = await client.patch(_url(ticket, lead), json={"note": "hi"})
    assert r.status_code == 403


async def test_unknown_ticket_or_task_is_404(client, case):
    ticket, lead = case
    missing = uuid.uuid4()
    assert (
        await client.patch(f"/api/tickets/{missing}/tasks/{lead.id}", json={"note": "x"})
    ).status_code == 404
    assert (
        await client.patch(f"/api/tickets/{ticket.id}/tasks/{missing}", json={"note": "x"})
    ).status_code == 404


async def test_closed_ticket_is_409(client, db, case):
    ticket, lead = case
    ticket.status = TicketStatus.resolved
    await db.commit()
    r = await client.patch(_url(ticket, lead), json={"note": "late"})
    assert r.status_code == 409
