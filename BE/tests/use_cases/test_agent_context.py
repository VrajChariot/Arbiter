import sqlalchemy as sa

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db import chat_repo
from app.adapters.db.models import Ticket, TicketEventRow, TicketReservation, TicketUnit, User
from app.agent.prompt import TicketContext, UnitKnowledgeEntry, build_prompt
from app.auth.passwords import hash_password
from app.domain.auth import Role
from app.domain.enums import CreatedBy, Priority, Scope, TicketEventKind, TicketStatus
from app.use_cases.agent_context import should_write_agent_wording, ticket_unit
from app.use_cases.handle_guest_message import handle_guest_message
from tests.fakes import FakeLLM
from tests.use_cases.test_handle_guest_message import decision

RSV = "rsv-3eeb36b503f1"
PASSWORD = "correct horse battery"


async def _staff(db, *, email: str, name: str, role: Role, team: str) -> User:
    user = User(
        email=email,
        name=name,
        role=role,
        team=team,
        password_hash=hash_password(PASSWORD),
    )
    db.add(user)
    await db.commit()
    return user


async def _hot_water_ticket(db, now) -> Ticket:
    await import_arbio(db, load_arbio("data/arbio"))
    ctx = await chat_repo.reservation_context(db, RSV)
    ticket = Ticket(
        title="Hot water off",
        scope=Scope.unit,
        status=TicketStatus.open,
        team="maintenance",
        priority=Priority.high,
        created_by=CreatedBy.agent,
        state={"what": "Hot water is off.", "why": "Guest cannot shower."},
        created_at=now,
        updated_at=now,
    )
    db.add(ticket)
    await db.flush()
    db.add(TicketReservation(ticket_id=ticket.id, reservation_id=RSV))
    db.add(TicketUnit(ticket_id=ticket.id, unit_id=ctx.unit_id))
    await db.commit()
    return ticket


def _ticket_context(notes: str) -> TicketContext:
    return TicketContext(
        number=14,
        title="Router not working",
        status="open",
        what="Router is down.",
        why="No internet.",
        notes=notes,
        open_tasks=["Check the router"],
    )


async def test_prompt_renders_ticket_notes_and_learned_answers(db, now):
    await import_arbio(db, load_arbio("data/arbio"))
    ctx = await chat_repo.reservation_context(db, RSV)
    prompt = build_prompt(
        ctx=ctx,
        knowledge=[],
        open_cases=[],
        history=[],
        text="Still nothing",
        now=now,
        ticket=_ticket_context("A spare router is in the hallway cupboard."),
        learned=[UnitKnowledgeEntry(question="Extra towels?", answer="Up to two sets.")],
    )
    assert "This ticket (ARB-14): Router not working; status open" in prompt
    assert "What is wrong: Router is down." in prompt
    assert (
        "Staff notes for this ticket (true; follow them): "
        "A spare router is in the hallway cupboard." in prompt
    )
    assert "Learned answers for this apartment (from colleagues):" in prompt
    assert "Q: Extra towels?\nA: Up to two sets." in prompt


async def test_prompt_says_none_without_learned_answers(db, now):
    await import_arbio(db, load_arbio("data/arbio"))
    ctx = await chat_repo.reservation_context(db, RSV)
    prompt = build_prompt(
        ctx=ctx,
        knowledge=[],
        open_cases=[],
        history=[],
        text="Hi",
        now=now,
        ticket=_ticket_context(""),
    )
    assert "Learned answers for this apartment (from colleagues):\n(none)" in prompt
    assert "Staff notes for this ticket (true; follow them): (none)" in prompt


async def test_owner_saves_context_and_event_is_written(client, db, now):
    ticket = await _hot_water_ticket(db, now)
    marco = await _staff(
        db, email="marco@arbiter.test", name="Marco", role=Role.specialist, team="guest_comms"
    )
    ticket.guest_owner_user_id = marco.id
    await db.commit()
    assert should_write_agent_wording(ticket)

    login = await client.post("/api/auth/login", json={"email": marco.email, "password": PASSWORD})
    assert login.status_code == 200

    body = {
        "what": "Hot water is off.",
        "why": "Guest cannot shower.",
        "notes": "Offer the spare boiler reset.",
    }
    resp = await client.put(f"/api/tickets/{ticket.id}/agent-context", json=body)
    assert resp.status_code == 200, resp.text
    assert resp.json()["notes"] == "Offer the spare boiler reset."
    assert resp.json()["edited_by_name"] == "Marco"

    await db.refresh(ticket)
    assert ticket.agent_notes == "Offer the spare boiler reset."
    assert not should_write_agent_wording(ticket)
    events = (
        (
            await db.execute(
                sa.select(TicketEventRow).where(
                    TicketEventRow.ticket_id == ticket.id,
                    TicketEventRow.kind == TicketEventKind.context_edited,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(events) == 1
    assert events[0].cause == "Agent context edited"

    read = await client.get(f"/api/tickets/{ticket.id}/agent-context")
    assert read.status_code == 200
    assert read.json()["notes"] == "Offer the spare boiler reset."
    unit = await ticket_unit(db, ticket.id)
    assert unit is not None
    assert read.json()["unit_id"] == unit.id


async def test_other_specialist_gets_404_on_agent_context(client, db, now):
    ticket = await _hot_water_ticket(db, now)
    owner = await _staff(
        db, email="marco@arbiter.test", name="Marco", role=Role.specialist, team="guest_comms"
    )
    await _staff(
        db, email="lena@arbiter.test", name="Lena", role=Role.specialist, team="guest_comms"
    )
    ticket.guest_owner_user_id = owner.id
    await db.commit()

    login = await client.post(
        "/api/auth/login", json={"email": "lena@arbiter.test", "password": PASSWORD}
    )
    assert login.status_code == 200
    assert (await client.get(f"/api/tickets/{ticket.id}/agent-context")).status_code == 404
    resp = await client.put(
        f"/api/tickets/{ticket.id}/agent-context",
        json={"what": "x", "why": "y", "notes": "z"},
    )
    assert resp.status_code == 404
    await db.refresh(ticket)
    assert ticket.agent_notes is None


async def test_manager_reads_agent_context_of_any_ticket(client, db, now):
    ticket = await _hot_water_ticket(db, now)
    await _staff(
        db, email="jonas@arbiter.test", name="Jonas", role=Role.manager, team="property_management"
    )
    login = await client.post(
        "/api/auth/login", json={"email": "jonas@arbiter.test", "password": PASSWORD}
    )
    assert login.status_code == 200
    resp = await client.get(f"/api/tickets/{ticket.id}/agent-context")
    assert resp.status_code == 200
    assert resp.json()["learned"] == []


HOT_WATER = decision(
    "new_issue",
    "no_heating_hot_water",
    summary="No hot water",
    what="Hot water is off.",
    why="Guest cannot shower.",
)
STEER = "Offer a 10-minute call with a colleague."


async def _guest_ticket(db, playbook, now, llm) -> Ticket:
    await import_arbio(db, load_arbio("data/arbio"))
    await db.commit()
    result = await handle_guest_message(
        db, llm=llm, playbook=playbook, reservation_id=RSV, text="No hot water", now=now
    )
    assert result.ticket_id is not None
    ticket = await db.get(Ticket, result.ticket_id)
    assert ticket is not None
    return ticket


async def test_thread_prompt_carries_staff_notes_and_staff_wording_stays_frozen(
    client, db, playbook, now
):
    llm = FakeLLM(
        [
            HOT_WATER,
            decision("new_issue", "no_heating_hot_water", what="Agent wording.", why="Agent why."),
        ]
    )
    ticket = await _guest_ticket(db, playbook, now, llm)
    marco = await _staff(
        db, email="marco@arbiter.test", name="Marco", role=Role.specialist, team="guest_comms"
    )
    ticket.guest_owner_user_id = marco.id
    await db.commit()
    login = await client.post("/api/auth/login", json={"email": marco.email, "password": PASSWORD})
    assert login.status_code == 200
    saved = await client.put(
        f"/api/tickets/{ticket.id}/agent-context",
        json={
            "what": "Staff: boiler stuck at F.28.",
            "why": "Guest cannot shower.",
            "notes": "Offer the spare router in the hallway cupboard.",
        },
    )
    assert saved.status_code == 200, saved.text
    number, ticket_id = ticket.number, ticket.id
    db.expire_all()

    await handle_guest_message(
        db,
        llm=llm,
        playbook=playbook,
        reservation_id=RSV,
        text="Still nothing",
        now=now,
        ticket_id=ticket_id,
    )
    prompt = llm.calls[-1]["prompt"]
    assert f"This ticket (ARB-{number}): " in prompt
    assert "What is wrong: Staff: boiler stuck at F.28." in prompt
    assert (
        "Staff notes for this ticket (true; follow them): "
        "Offer the spare router in the hallway cupboard." in prompt
    )

    await db.refresh(ticket)
    assert ticket.state["what"] == "Staff: boiler stuck at F.28."
    assert ticket.state["why"] == "Guest cannot shower."


async def test_steer_reaches_next_agent_turn_but_never_the_guest_thread(client, db, playbook, now):
    llm = FakeLLM([HOT_WATER, decision("new_issue", "no_heating_hot_water", reply="Checking.")])
    ticket = await _guest_ticket(db, playbook, now, llm)
    marco = await _staff(
        db, email="marco@arbiter.test", name="Marco", role=Role.specialist, team="guest_comms"
    )
    ticket.guest_owner_user_id = marco.id
    await db.commit()
    login = await client.post("/api/auth/login", json={"email": marco.email, "password": PASSWORD})
    assert login.status_code == 200
    steered = await client.post(f"/api/tickets/{ticket.id}/steer", json={"text": STEER})
    assert steered.status_code == 200, steered.text

    await handle_guest_message(
        db,
        llm=llm,
        playbook=playbook,
        reservation_id=RSV,
        text="Still nothing",
        now=now,
        ticket_id=ticket.id,
    )
    assert f"Staff notes for this turn:\n- {STEER}" in llm.calls[-1]["prompt"]

    assert ticket.conversation_id is not None
    guest_view = await chat_repo.list_messages(db, ticket.conversation_id)
    assert all(STEER not in message.text for message in guest_view)
    private = await chat_repo.list_messages(db, ticket.conversation_id, include_private=True)
    assert any(STEER in message.text for message in private)
