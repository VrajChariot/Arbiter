import sqlalchemy as sa

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.arbio_people import staff_from_people
from app.adapters.db.models import Message, OutboundMessage, Reservation, Ticket, UnitHold, User
from app.auth.passwords import hash_password
from app.cli import apply_staff
from app.domain.auth import Role
from app.domain.enums import CLOSED_STATUSES, MessageRole, TicketStatus
from app.main import app
from tests.fakes import FakeLLM

PASS = "test-staff-password"
MANAGER = "jonas.albrecht@arbio.example"
SETTLED = CLOSED_STATUSES | {TicketStatus.close_proposed}


async def _setup(client, db) -> None:
    ds = load_arbio("data/arbio")
    await import_arbio(db, ds)
    await apply_staff(db, staff_from_people(ds.people), hash_password(PASS))
    await db.commit()
    login = await client.post("/api/auth/login", json={"email": MANAGER, "password": PASS})
    assert login.status_code == 200


async def _unit_with_stays(db):
    row = (
        await db.execute(
            sa.select(Reservation.unit_id, Reservation.check_in, Reservation.check_out)
            .where(Reservation.status != "cancelled")
            .order_by(Reservation.check_in)
            .limit(1)
        )
    ).one()
    return row.unit_id, row.check_in, row.check_out


async def _overlap_count(db, unit_id, start, end) -> int:
    return (
        await db.execute(
            sa.select(sa.func.count())
            .select_from(Reservation)
            .where(
                Reservation.unit_id == unit_id,
                Reservation.check_in < end,
                Reservation.check_out > start,
                Reservation.status != "cancelled",
            )
        )
    ).scalar_one()


async def test_closure_fans_out_drafts_and_nothing_reaches_guest_before_approval(client, db):
    await _setup(client, db)
    unit_id, start, end = await _unit_with_stays(db)
    expected = await _overlap_count(db, unit_id, start, end)
    assert expected >= 1

    body = {"start": start.isoformat(), "end": end.isoformat(), "reason": "Water damage"}
    resp = await client.post(f"/api/units/{unit_id}/closures", json=body)
    assert resp.status_code == 201, resp.text
    out = resp.json()
    assert len(out["child_ticket_ids"]) == expected
    assert len(out["outbound_ids"]) == expected

    parent = await db.get(Ticket, out["parent_ticket_id"])
    assert parent is not None and parent.scope == "unit"
    assert await db.scalar(sa.select(sa.func.count()).select_from(UnitHold)) == 1
    children = (
        (await db.execute(sa.select(Ticket).where(Ticket.parent_id == parent.id))).scalars().all()
    )
    assert len(children) == expected

    drafts = (
        (
            await db.execute(
                sa.select(OutboundMessage).where(
                    OutboundMessage.ticket_id.in_([c.id for c in children])
                )
            )
        )
        .scalars()
        .all()
    )
    options = " ".join(app.state.playbook.get().unit_closure.guest_options)
    for d in drafts:
        assert d.status == "draft"
        assert options in d.text and "Water damage" in d.text
    assert await db.scalar(sa.select(sa.func.count()).select_from(Message)) == 0

    listing = await client.get("/api/outbound", params={"status": "draft"})
    assert listing.status_code == 200 and len(listing.json()) == expected

    first = drafts[0].id
    approved = await client.post(f"/api/outbound/{first}/approve", json={})
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "sent"
    again = await client.post(f"/api/outbound/{first}/approve", json={})
    assert again.status_code == 409
    assert await db.scalar(sa.select(sa.func.count()).select_from(Message)) == 1
    msg = (await db.execute(sa.select(Message))).scalars().one()
    assert msg.role is MessageRole.human

    child_id = drafts[0].ticket_id
    db.expire_all()
    child = await db.get(Ticket, child_id)
    assert child.status in SETTLED
    if expected > 1:
        parent = await db.get(Ticket, out["parent_ticket_id"])
        assert parent.status not in SETTLED


async def test_reject_keeps_guest_silent_and_blocks_later_decisions(client, db):
    await _setup(client, db)
    unit_id, start, end = await _unit_with_stays(db)
    resp = await client.post(
        f"/api/units/{unit_id}/closures",
        json={"start": start.isoformat(), "end": end.isoformat(), "reason": "Pipe repair"},
    )
    assert resp.status_code == 201, resp.text
    outbound_id = resp.json()["outbound_ids"][0]
    rejected = await client.post(f"/api/outbound/{outbound_id}/reject")
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
    assert (await client.post(f"/api/outbound/{outbound_id}/reject")).status_code == 409
    assert (await client.post(f"/api/outbound/{outbound_id}/approve", json={})).status_code == 409
    assert await db.scalar(sa.select(sa.func.count()).select_from(Message)) == 0


async def test_model_draft_is_used_when_it_keeps_the_options(client, db):
    await _setup(client, db)
    unit_id, start, end = await _unit_with_stays(db)
    options = " ".join(app.state.playbook.get().unit_closure.guest_options)
    previous = app.state.llm
    app.state.llm = FakeLLM([{"text": f"We need your unit for repairs. {options}"}] * 5)
    try:
        resp = await client.post(
            f"/api/units/{unit_id}/closures",
            json={"start": start.isoformat(), "end": end.isoformat(), "reason": "Repairs"},
        )
    finally:
        app.state.llm = previous
    assert resp.status_code == 201, resp.text
    listing = (await client.get("/api/outbound")).json()
    assert all("We need your unit for repairs." in row["text"] for row in listing)


async def test_no_affected_reservations_creates_parent_only(client, db):
    await _setup(client, db)
    unit_id, _, _ = await _unit_with_stays(db)
    body = {"start": "2030-01-01", "end": "2030-01-03", "reason": "Renovation"}
    resp = await client.post(f"/api/units/{unit_id}/closures", json=body)
    assert resp.status_code == 201, resp.text
    out = resp.json()
    assert out["child_ticket_ids"] == [] and out["outbound_ids"] == []


async def test_bad_dates_and_specialists_are_refused(client, db):
    await _setup(client, db)
    unit_id, start, _ = await _unit_with_stays(db)
    bad = await client.post(
        f"/api/units/{unit_id}/closures",
        json={"start": start.isoformat(), "end": start.isoformat(), "reason": "x"},
    )
    assert bad.status_code == 422

    await db.execute(sa.update(User).where(User.email == MANAGER).values(role=Role.specialist))
    await db.commit()
    await client.post("/api/auth/login", json={"email": MANAGER, "password": PASS})
    forbidden = await client.post(
        f"/api/units/{unit_id}/closures",
        json={"start": start.isoformat(), "end": "2030-01-02", "reason": "x"},
    )
    assert forbidden.status_code == 403
    assert (await client.get("/api/metrics/summary")).status_code == 403


async def test_metrics_summary_shape(client, db):
    await _setup(client, db)
    resp = await client.get("/api/metrics/summary")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    for key in (
        "tickets_total",
        "resolved_by_agent_pct",
        "handoffs",
        "suggestion_acceptance_pct",
        "avg_tokens_per_ticket",
        "avg_cost_per_ticket_usd",
        "agent_turn_p50_latency_ms",
        "triage",
    ):
        assert key in body
    assert isinstance(body["triage"], list)
