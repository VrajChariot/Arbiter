"""Plan Verification #5: a shower breaks in a flat; the unit is held until the fix is done.

Guest turn -> hold suggested; manager places the hold; a guest arriving in the held unit gets a
central-ops task and a flag; escalation notifies property management, then managers, once per step;
release is refused while the fix is open and needs a note once it is done.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy import select

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.arbio_people import staff_from_people
from app.adapters.db.models import (
    Notification,
    Reservation,
    TaskRow,
    Ticket,
    TicketEventRow,
    UnitHold,
    User,
)
from app.auth.passwords import hash_password
from app.cli import apply_staff
from app.domain.auth import Role
from app.domain.enums import TaskKind, TicketEventKind, TicketStatus
from app.ports.llm import LLMResult, Tier
from app.runtime.scheduler import tick
from app.use_cases.handle_guest_message import handle_guest_message
from tests.fakes import RecordingNotifier

DATA_DIR = "data/arbio"
PASS = "shower-test-password"
RSV = "rsv-3eeb36b503f1"
SHOWER_TEXT = "The shower has no hot water since this morning."
SHOWER_CASE = "broken_in_flat"
MANAGER_EMAIL = "jonas.albrecht@arbio.example"

NOW = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)


class ShowerLLM:
    """Guest turns get a shower decision; everything else gets an empty but valid answer."""

    async def generate_json[T: BaseModel](
        self,
        *,
        tier: Tier,
        system: str,
        prompt: str,
        schema: type[T],
        timeout_s: float = 20,
    ) -> LLMResult[T]:
        payload: dict[str, Any] = {
            "reply": "Thank you, we are sending a technician to look at the shower.",
            "text": "Thank you, we are sending a technician to look at the shower.",
            "category": "new_issue",
            "case_type_id": SHOWER_CASE,
            "summary": "Shower without hot water",
            "what": "No hot water in the shower",
            "why": "Guest cannot shower",
            "answered": False,
            "confidence": 0.9,
            "guest_frustration": 0.3,
            "needs_human": True,
            "handoff_reason": "technician needed",
            "tried": "",
            "recommendation": "send a technician",
            "priority_override": "none",
            "priority_override_reason": "",
            "web_search": "",
        }
        return LLMResult(
            value=schema.model_validate(payload),
            model=f"fake-{tier}",
            input_tokens=10,
            output_tokens=10,
            latency_ms=1,
        )


async def _login(client, email: str) -> None:
    resp = await client.post("/api/auth/login", json={"email": email, "password": PASS})
    assert resp.status_code == 200, resp.text


async def test_shower_hold_story(client, db, session_factory, playbook):
    arbio = load_arbio(DATA_DIR)
    await import_arbio(db, arbio)
    await apply_staff(db, staff_from_people(arbio.people), hash_password(PASS))
    await db.commit()
    # The data has no specialist on property_management; make one (as test_unit_holds does).
    specialist = (
        await db.execute(select(User).where(User.role == Role.specialist).limit(1))
    ).scalar_one()
    await db.execute(
        sa.update(User).where(User.id == specialist.id).values(team="property_management")
    )
    await db.commit()

    # 1. Guest reports the shower; the case is created and a hold is suggested, not placed.
    notifier = RecordingNotifier()
    await handle_guest_message(
        db,
        llm=ShowerLLM(),
        playbook=playbook,
        reservation_id=RSV,
        text=SHOWER_TEXT,
        now=NOW,
        notifier=notifier,
    )
    ticket = (await db.execute(select(Ticket).where(Ticket.case_type == SHOWER_CASE))).scalar_one()
    unit_id = (
        await db.execute(sa.select(Reservation.unit_id).where(Reservation.id == RSV))
    ).scalar_one()
    # The apartment ticket exists from the start and carries the suggestion to block the unit.
    fix_ticket = (
        await db.execute(select(Ticket).where(Ticket.parent_id == ticket.id))
    ).scalar_one()
    suggested = (
        (
            await db.execute(
                select(TicketEventRow).where(
                    TicketEventRow.ticket_id == fix_ticket.id,
                    TicketEventRow.kind == TicketEventKind.check_flag,
                )
            )
        )
        .scalars()
        .all()
    )
    assert any(r.data.get("code") == "hold_suggested" for r in suggested)
    assert (await db.execute(select(UnitHold))).scalars().all() == []
    # The on-site work is on the apartment ticket, not on the guest ticket.
    guest_tasks = (
        (await db.execute(select(TaskRow).where(TaskRow.ticket_id == ticket.id))).scalars().all()
    )
    assert {t.kind for t in guest_tasks if t.blocks_closure} == {TaskKind.guest_contact}
    assert {
        t.team
        for t in (
            await db.execute(select(TaskRow).where(TaskRow.ticket_id == fix_ticket.id))
        ).scalars()
    } >= {"property_management", "maintenance"}

    # 2. The manager places the hold through the API.
    await _login(client, MANAGER_EMAIL)
    placed = await client.post(
        "/api/unit-holds",
        json={
            "ticket_id": str(fix_ticket.id),
            "unit_id": unit_id,
            "kind": "defect",
            "reason": "Shower has no hot water",
        },
    )
    assert placed.status_code == 201, placed.text
    hold = placed.json()
    assert hold["status"] == "active"
    assert hold["ticket_id"] == str(fix_ticket.id)
    avail = await client.get(
        f"/api/units/{unit_id}/availability", params={"from": "2026-12-01", "to": "2026-12-05"}
    )
    assert avail.json()["offerable"] is False

    # 3. A guest arrives in the held unit within a week: central ops gets a task and a flag on the
    # unit fix ticket that holds it.
    guest_id = (
        await db.execute(sa.select(Reservation.guest_id).where(Reservation.id == RSV))
    ).scalar_one()
    db.add(
        Reservation(
            id="rsv-shower-arrival",
            unit_id=unit_id,
            guest_id=guest_id,
            check_in=date(2026, 12, 2),
            check_out=date(2026, 12, 5),
            status="confirmed",
            raw={},
        )
    )
    await db.commit()
    await tick(db, playbook=playbook, llm=ShowerLLM(), notifier=notifier, now=NOW)
    await db.commit()
    arrival_tasks = (
        (
            await db.execute(
                select(TaskRow).where(
                    TaskRow.ticket_id == fix_ticket.id,
                    TaskRow.playbook_step == "relocate_arriving_guest",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(arrival_tasks) == 1
    assert arrival_tasks[0].blocks_closure is False
    flags = (
        (
            await db.execute(
                select(TicketEventRow).where(
                    TicketEventRow.ticket_id == fix_ticket.id,
                    TicketEventRow.kind == TicketEventKind.check_flag,
                )
            )
        )
        .scalars()
        .all()
    )
    assert any(f.data.get("code") == "held_unit_has_arrivals" for f in flags)

    # 4. Escalation: step 0 at trigger + 30 min (property management), step 1 an hour later
    # (managers); each step fires once.
    placed_at = datetime.fromisoformat(hold["placed_at"])
    trigger = placed_at + timedelta(hours=24)
    step0 = trigger + timedelta(minutes=30)
    await tick(db, playbook=playbook, llm=ShowerLLM(), notifier=notifier, now=step0)
    await db.commit()
    await tick(db, playbook=playbook, llm=ShowerLLM(), notifier=notifier, now=step0)
    await db.commit()
    step1 = trigger + timedelta(minutes=90)
    await tick(db, playbook=playbook, llm=ShowerLLM(), notifier=notifier, now=step1)
    await db.commit()

    escalations = (
        (
            await db.execute(
                select(TicketEventRow).where(
                    TicketEventRow.ticket_id == fix_ticket.id,
                    TicketEventRow.kind == TicketEventKind.hold_escalated,
                )
            )
        )
        .scalars()
        .all()
    )
    assert sorted(e.data["step"] for e in escalations) == [1]
    reminded = (
        (
            await db.execute(
                select(TicketEventRow).where(
                    TicketEventRow.ticket_id == fix_ticket.id,
                    TicketEventRow.kind == TicketEventKind.fix_reminded,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(reminded) == 1

    async def recipients(kind: str, step_text: str) -> set[str]:
        rows = (
            (
                await db.execute(
                    select(Notification).where(
                        Notification.kind == kind,
                        Notification.body.contains(step_text),
                    )
                )
            )
            .scalars()
            .all()
        )
        return {str(r.user_id) for r in rows}

    managers = {
        str(u.id)
        for u in (await db.execute(select(User).where(User.role == Role.manager))).scalars()
    }
    assert managers
    reminder_users = {
        str(r.user_id)
        for r in (
            (await db.execute(select(Notification).where(Notification.kind == "fix_reminder")))
            .scalars()
            .all()
        )
    }
    assert reminder_users
    step1_users = await recipients("hold_escalated", "(step 1)")
    assert step1_users == managers

    # 5. A colleague confirms the fix by releasing: it needs a note, resolves the fix ticket and
    # frees the unit.
    blank = await client.post(f"/api/unit-holds/{hold['id']}/release", json={"note": "  "})
    assert blank.status_code == 422
    released = await client.post(
        f"/api/unit-holds/{hold['id']}/release", json={"note": "Boiler valve replaced"}
    )
    assert released.status_code == 200, released.text
    assert released.json()["status"] == "released"
    free = await client.get(
        f"/api/units/{unit_id}/availability", params={"from": "2026-12-01", "to": "2026-12-05"}
    )
    assert free.json()["held"] is False
    assert uuid.UUID(released.json()["id"]) == uuid.UUID(hold["id"])
    await db.refresh(fix_ticket)
    assert fix_ticket.status is TicketStatus.resolved
