from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db.models import Notification, TaskRow, Ticket, TicketEventRow, User
from app.adapters.db.ticket_store import PostgresTicketStore
from app.auth.field_links import sign_field_link
from app.auth.passwords import hash_password
from app.domain.auth import Role
from app.domain.enums import TaskStatus, TicketEventKind, TicketStatus
from app.domain.tasks import Task, lead_task
from app.use_cases.handle_guest_message import handle_guest_message
from tests.fakes import FakeLLM

RSV = "rsv-3eeb36b503f1"
PASSWORD = "correct horse battery"

LLM_SCRIPT: list[dict[str, Any] | Exception] = [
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


async def _case(db, playbook, now) -> Ticket:
    await handle_guest_message(
        db,
        llm=FakeLLM(LLM_SCRIPT),
        playbook=playbook,
        reservation_id=RSV,
        text="No hot water",
        now=now,
    )
    await db.commit()
    return (await db.execute(sa.select(Ticket))).scalars().one()


async def _field_user(db, team: str, email: str) -> User:
    user = User(email=email, name=email.split("@")[0].title(), role=Role.field, team=team)
    db.add(user)
    await db.commit()
    return user


async def _lead(db, ticket_id) -> Task:
    case = await PostgresTicketStore(db).get_case(ticket_id)
    assert case is not None
    lead = lead_task(case)
    assert lead is not None
    return lead


async def _login(client, marco) -> None:  # noqa: ANN001
    response = await client.post(
        "/api/auth/login", json={"email": marco.email, "password": PASSWORD}
    )
    assert response.status_code == 200


async def test_field_link_with_bad_token_is_401(client):
    response = await client.get("/api/field/tasks/not-a-token")
    assert response.status_code == 401
    assert response.json()["detail"] == "This task link is invalid or has expired"


async def test_assign_mails_task_and_field_fix_closes_path(client, db, marco, playbook, now):  # noqa: ANN001
    ticket = await _case(db, playbook, now)
    lead = await _lead(db, ticket.id)
    tech = await _field_user(db, lead.team, "tech@arbiter.test")
    await _login(client, marco)

    patched = await client.patch(
        f"/api/tickets/{ticket.id}", json={"assignee_user_id": str(tech.id)}
    )
    assert patched.status_code == 200
    mails = (
        (await db.execute(sa.select(Notification).where(Notification.kind == "assignment")))
        .scalars()
        .all()
    )
    assert [m.user_id for m in mails] == [tech.id]

    token = sign_field_link(ticket.id, tech.id)
    view = await client.get(f"/api/field/tasks/{token}")
    assert view.status_code == 200
    assert view.json()["ticket_number"] == ticket.number

    reply = await client.post(
        f"/api/field/tasks/{token}/reply", json={"kind": "fixed", "note": "Valve replaced"}
    )
    assert reply.status_code == 200
    row = await db.get(TaskRow, lead.id)
    await db.refresh(row)
    assert row.status is TaskStatus.done

    # the same technician can no longer reply once the task is finished
    again = await client.post(f"/api/field/tasks/{token}/reply", json={"kind": "note", "note": "x"})
    assert again.status_code == 409


async def test_cannot_fix_waits_and_notifies_staff(client, db, marco, playbook, now):  # noqa: ANN001
    ticket = await _case(db, playbook, now)
    lead = await _lead(db, ticket.id)
    tech = await _field_user(db, lead.team, "cant@arbiter.test")
    await _login(client, marco)
    await client.patch(f"/api/tickets/{ticket.id}", json={"assignee_user_id": str(tech.id)})

    token = sign_field_link(ticket.id, tech.id)
    reply = await client.post(
        f"/api/field/tasks/{token}/reply", json={"kind": "cannot_fix", "note": "Needs a plumber"}
    )
    assert reply.status_code == 200
    row = await db.get(TaskRow, lead.id)
    await db.refresh(row)
    assert row.status is TaskStatus.waiting
    kinds = (await db.execute(sa.select(Notification.kind))).scalars().all()
    assert "field_cannot_fix" in kinds


async def test_reassigned_link_gets_403(client, db, marco, playbook, now):  # noqa: ANN001
    ticket = await _case(db, playbook, now)
    lead = await _lead(db, ticket.id)
    first = await _field_user(db, lead.team, "first@arbiter.test")
    second = await _field_user(db, lead.team, "second@arbiter.test")
    await _login(client, marco)
    await client.patch(f"/api/tickets/{ticket.id}", json={"assignee_user_id": str(first.id)})
    await client.patch(f"/api/tickets/{ticket.id}", json={"assignee_user_id": str(second.id)})

    old = sign_field_link(ticket.id, first.id)
    response = await client.get(f"/api/field/tasks/{old}")
    assert response.status_code == 403
    assert response.json()["detail"] == "This task was reassigned"


async def test_assign_rejects_other_team(client, db, marco, playbook, now):  # noqa: ANN001
    ticket = await _case(db, playbook, now)
    outsider = await _field_user(db, "some_other_team", "outsider@arbiter.test")
    await _login(client, marco)
    response = await client.patch(
        f"/api/tickets/{ticket.id}", json={"assignee_user_id": str(outsider.id)}
    )
    assert response.status_code == 422


async def test_priority_needs_reason_and_resolve_needs_note(client, db, marco, playbook, now):  # noqa: ANN001
    ticket = await _case(db, playbook, now)
    await _login(client, marco)
    no_reason = await client.patch(f"/api/tickets/{ticket.id}", json={"priority": "low"})
    assert no_reason.status_code == 422
    ok = await client.patch(
        f"/api/tickets/{ticket.id}", json={"priority": "low", "priority_reason": "Guest is fine"}
    )
    assert ok.status_code == 200
    no_note = await client.patch(f"/api/tickets/{ticket.id}", json={"status": "resolved"})
    assert no_note.status_code == 409


async def test_reject_then_confirm_close(client, db, marco, playbook, now):  # noqa: ANN001
    ticket = await _case(db, playbook, now)
    await _login(client, marco)
    early = await client.post(
        f"/api/tickets/{ticket.id}/confirm-close", json={"resolution_note": "Done"}
    )
    assert early.status_code == 409

    ticket.status = TicketStatus.close_proposed
    await db.commit()
    rejected = await client.post(
        f"/api/tickets/{ticket.id}/reject-close", json={"reason": "Not yet"}
    )
    assert rejected.status_code == 200
    await db.refresh(ticket)
    assert ticket.status is TicketStatus.in_progress

    ticket.status = TicketStatus.close_proposed
    await db.commit()
    confirmed = await client.post(
        f"/api/tickets/{ticket.id}/confirm-close", json={"resolution_note": "Heating restored"}
    )
    # this case holds its unit, so the unit-hold gate stops the close
    assert confirmed.status_code == 409
    assert confirmed.json()["detail"] == "The unit hold is not released"


async def test_field_reply_writes_exactly_one_triage_event(client, db, marco, playbook, now):  # noqa: ANN001
    ticket = await _case(db, playbook, now)
    lead = await _lead(db, ticket.id)
    tech = await _field_user(db, lead.team, "triage@arbiter.test")
    await _login(client, marco)
    assert (
        await client.patch(f"/api/tickets/{ticket.id}", json={"assignee_user_id": str(tech.id)})
    ).status_code == 200

    token = sign_field_link(ticket.id, tech.id)
    reply = await client.post(
        f"/api/field/tasks/{token}/reply", json={"kind": "note", "note": "Checked the boiler"}
    )
    assert reply.status_code == 200
    triage = (
        (
            await db.execute(
                sa.select(Ticket.id, TicketEventRow)
                .join(TicketEventRow, TicketEventRow.ticket_id == Ticket.id)
                .where(
                    Ticket.id == ticket.id,
                    TicketEventRow.kind == TicketEventKind.triage,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(triage) == 1


async def test_list_flags_overdue_open_task(client, db, marco, playbook, now):  # noqa: ANN001
    ticket = await _case(db, playbook, now)
    lead = await _lead(db, ticket.id)
    row = await db.get(TaskRow, lead.id)
    row.due_at = now - timedelta(days=1)
    await db.commit()
    await _login(client, marco)
    listed = (await client.get("/api/tickets")).json()
    mine = next(t for t in listed if t["id"] == str(ticket.id))
    assert mine["overdue"] is True
    assert isinstance(mine["issues"], list)
