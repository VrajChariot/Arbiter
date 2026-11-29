from datetime import timedelta

import sqlalchemy as sa

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db import chat_repo, knowledge_repo
from app.adapters.db.models import (
    Ticket,
    TicketEventRow,
    TicketReservation,
    TicketUnit,
    Unit,
    UnitKnowledge,
    User,
)
from app.agent.prompt import UnitKnowledgeEntry
from app.auth.passwords import hash_password
from app.domain.agent_context import LearnIn
from app.domain.auth import Role
from app.domain.enums import CreatedBy, Priority, Scope, TicketEventKind, TicketStatus
from app.use_cases.agent_context import learn_from_reply, ticket_unit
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


async def test_learned_for_unit_is_newest_first_capped_and_unit_scoped(db, now):
    await import_arbio(db, load_arbio("data/arbio"))
    units = (await db.execute(sa.select(Unit.id).order_by(Unit.id))).scalars().all()
    unit_a, unit_b = units[0], units[1]
    for i in range(22):
        await knowledge_repo.save_learned(
            db,
            unit_id=unit_a,
            question=f"Q{i}",
            answer=f"A{i}",
            ticket_id=None,
            user_id=None,
            now=now + timedelta(minutes=i),
        )
    await knowledge_repo.save_learned(
        db,
        unit_id=unit_b,
        question="Other unit",
        answer="Elsewhere",
        ticket_id=None,
        user_id=None,
        now=now,
    )
    await db.commit()

    learned = await knowledge_repo.learned_for_unit(db, unit_a)
    assert len(learned) == 20
    assert learned[0] == UnitKnowledgeEntry(question="Q21", answer="A21")
    assert learned[-1] == UnitKnowledgeEntry(question="Q2", answer="A2")
    assert all(entry.question != "Other unit" for entry in learned)

    other = await knowledge_repo.learned_for_unit(db, unit_b)
    assert other == [UnitKnowledgeEntry(question="Other unit", answer="Elsewhere")]


async def test_learn_from_reply_creates_row_and_event(db, now):
    ticket = await _hot_water_ticket(db, now)
    marco = await _staff(
        db, email="marco@arbiter.test", name="Marco", role=Role.specialist, team="guest_comms"
    )
    unit = await ticket_unit(db, ticket.id)
    assert unit is not None

    row = await learn_from_reply(
        db,
        ticket=ticket,
        unit_id=unit.id,
        learn=LearnIn(question="How many towels?", answer="Up to two sets."),
        user_id=marco.id,
        now=now,
    )
    await db.commit()

    stored = await db.get(UnitKnowledge, row.id)
    assert stored.unit_id == unit.id
    assert stored.source_ticket_id == ticket.id
    assert stored.answered_by_user_id == marco.id
    events = (
        (
            await db.execute(
                sa.select(TicketEventRow).where(
                    TicketEventRow.ticket_id == ticket.id,
                    TicketEventRow.kind == TicketEventKind.knowledge_learned,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(events) == 1
    assert events[0].cause == f"Saved as an answer for {unit.name}"


async def test_knowledge_endpoints_permissions(client, db, now):
    ticket = await _hot_water_ticket(db, now)
    marco = await _staff(
        db, email="marco@arbiter.test", name="Marco", role=Role.specialist, team="guest_comms"
    )
    await _staff(
        db, email="jonas@arbiter.test", name="Jonas", role=Role.manager, team="property_management"
    )
    unit = await ticket_unit(db, ticket.id)
    assert unit is not None
    row = await learn_from_reply(
        db,
        ticket=ticket,
        unit_id=unit.id,
        learn=LearnIn(question="Towels?", answer="Two sets."),
        user_id=marco.id,
        now=now,
    )
    await db.commit()
    knowledge_id = str(row.id)

    login = await client.post("/api/auth/login", json={"email": marco.email, "password": PASSWORD})
    assert login.status_code == 200
    listed = await client.get(f"/api/units/{unit.id}/knowledge")
    assert listed.status_code == 200
    assert listed.json()[0]["answered_by_name"] == "Marco"
    assert listed.json()[0]["source_ticket_number"] == ticket.number

    edit = {"question": "Towels?", "answer": "Two sets, hallway cabinet."}
    assert (await client.patch(f"/api/unit-knowledge/{knowledge_id}", json=edit)).status_code == 403
    assert (await client.delete(f"/api/unit-knowledge/{knowledge_id}")).status_code == 403

    login = await client.post(
        "/api/auth/login", json={"email": "jonas@arbiter.test", "password": PASSWORD}
    )
    assert login.status_code == 200
    patched = await client.patch(f"/api/unit-knowledge/{knowledge_id}", json=edit)
    assert patched.status_code == 200, patched.text
    assert patched.json()["answer"] == "Two sets, hallway cabinet."

    assert (await client.delete(f"/api/unit-knowledge/{knowledge_id}")).status_code == 204
    assert (await client.delete(f"/api/unit-knowledge/{knowledge_id}")).status_code == 404


TOWELS_Q = "How many extra towels can I get?"
TOWELS_A = "Up to two extra sets, in the hallway cabinet."
SAME_UNIT_RSV = "rsv-ab1caa1e96cf"
OTHER_UNIT_RSV = "rsv-6410cb9306b8"


async def test_answer_saved_by_a_person_reaches_the_next_guest_of_that_unit_only(
    client, db, playbook, now
):
    await import_arbio(db, load_arbio("data/arbio"))
    await db.commit()
    llm = FakeLLM(
        [
            decision(
                "new_issue",
                "no_heating_hot_water",
                summary="No hot water",
                what="Hot water is off.",
                why="Guest cannot shower.",
            ),
            decision("question", reply="Checking.", summary="Extra towels"),
        ]
    )
    first = await handle_guest_message(
        db, llm=llm, playbook=playbook, reservation_id=RSV, text="No hot water", now=now
    )
    assert first.ticket_id is not None
    ticket = await db.get(Ticket, first.ticket_id)
    assert ticket is not None
    marco = await _staff(
        db, email="marco@arbiter.test", name="Marco", role=Role.specialist, team="guest_comms"
    )
    ticket.guest_owner_user_id = marco.id
    await db.commit()
    login = await client.post("/api/auth/login", json={"email": marco.email, "password": PASSWORD})
    assert login.status_code == 200
    assert (await client.post(f"/api/tickets/{ticket.id}/takeover")).status_code == 200
    sent = await client.post(
        f"/api/tickets/{ticket.id}/messages",
        json={"text": TOWELS_A, "learn": {"question": TOWELS_Q, "answer": TOWELS_A}},
    )
    assert sent.status_code == 200, sent.text

    unit = await ticket_unit(db, ticket.id)
    assert unit is not None
    rows = (
        (await db.execute(sa.select(UnitKnowledge).where(UnitKnowledge.unit_id == unit.id)))
        .scalars()
        .all()
    )
    assert [(r.question, r.answer, r.source_ticket_id) for r in rows] == [
        (TOWELS_Q, TOWELS_A, ticket.id)
    ]
    learned_event = (
        await db.execute(
            sa.select(TicketEventRow).where(
                TicketEventRow.ticket_id == ticket.id,
                TicketEventRow.kind == TicketEventKind.knowledge_learned,
            )
        )
    ).scalar_one()
    assert learned_event.cause == f"Saved as an answer for {unit.name}"

    await handle_guest_message(
        db, llm=llm, playbook=playbook, reservation_id=SAME_UNIT_RSV, text=TOWELS_Q, now=now
    )
    assert (
        f"Learned answers for this apartment (from colleagues):\nQ: {TOWELS_Q}\nA: {TOWELS_A}"
        in llm.calls[-1]["prompt"]
    )

    await handle_guest_message(
        db, llm=llm, playbook=playbook, reservation_id=OTHER_UNIT_RSV, text=TOWELS_Q, now=now
    )
    assert TOWELS_A not in llm.calls[-1]["prompt"]
