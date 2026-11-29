from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db.models import Conversation, Ticket, User
from app.auth.passwords import hash_password
from app.domain.auth import Role
from app.domain.enums import CreatedBy, Priority, Scope, TicketStatus

PASSWORD = "correct horse battery"


async def _user(db, email: str, name: str, role: Role) -> User:
    user = User(
        email=email,
        name=name,
        role=role,
        team="guest_comms",
        password_hash=hash_password(PASSWORD),
    )
    db.add(user)
    await db.flush()
    return user


def _ticket(now, owner: User, title: str) -> Ticket:
    return Ticket(
        title=title,
        scope=Scope.unit,
        status=TicketStatus.open,
        team="guest_comms",
        priority=Priority.high,
        created_by=CreatedBy.agent,
        guest_owner_user_id=owner.id,
        created_at=now,
        updated_at=now,
    )


async def _login(client, email: str) -> None:
    resp = await client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200, resp.text


async def test_specialist_cannot_reach_another_specialists_ticket(client, db, now):
    await import_arbio(db, load_arbio("data/arbio"))
    lena = await _user(db, "lena@arbiter.test", "Lena", Role.specialist)
    tomas = await _user(db, "tomas@arbiter.test", "Tomas", Role.specialist)
    mine = _ticket(now, lena, "Mine")
    theirs = _ticket(now, tomas, "Theirs")
    db.add_all([mine, theirs])
    await db.commit()

    await _login(client, lena.email)
    assert (await client.get(f"/api/tickets/{theirs.id}")).status_code == 404
    assert (await client.get(f"/api/tickets/{theirs.id}/conversation")).status_code == 404
    assert (await client.post(f"/api/tickets/{theirs.id}/takeover")).status_code == 404
    assert (await client.get(f"/api/tickets/{theirs.id}/agent-context")).status_code == 404
    assert (await client.get(f"/api/tickets/{mine.id}")).status_code == 200


async def test_board_lists_only_own_tickets_for_specialist(client, db, now):
    await import_arbio(db, load_arbio("data/arbio"))
    lena = await _user(db, "lena@arbiter.test", "Lena", Role.specialist)
    tomas = await _user(db, "tomas@arbiter.test", "Tomas", Role.specialist)
    mine = _ticket(now, lena, "Mine")
    theirs = _ticket(now, tomas, "Theirs")
    db.add_all([mine, theirs])
    await db.commit()

    await _login(client, lena.email)
    listed = (await client.get("/api/tickets")).json()
    assert [t["id"] for t in listed] == [str(mine.id)]
    assert listed[0]["guest_owner_name"] == "Lena"


async def test_manager_sees_every_ticket(client, db, now):
    await import_arbio(db, load_arbio("data/arbio"))
    lena = await _user(db, "lena@arbiter.test", "Lena", Role.specialist)
    tomas = await _user(db, "tomas@arbiter.test", "Tomas", Role.specialist)
    jonas = await _user(db, "jonas@arbiter.test", "Jonas", Role.manager)
    first = _ticket(now, lena, "Mine")
    second = _ticket(now, tomas, "Theirs")
    db.add_all([first, second])
    await db.commit()

    await _login(client, jonas.email)
    listed = (await client.get("/api/tickets")).json()
    assert {t["id"] for t in listed} == {str(first.id), str(second.id)}
    assert (await client.get(f"/api/tickets/{second.id}")).status_code == 200


async def test_tickets_the_agent_resolved_are_for_managers_only(client, db, now):
    await import_arbio(db, load_arbio("data/arbio"))
    lena = await _user(db, "lena@arbiter.test", "Lena", Role.specialist)
    boss = await _user(db, "boss@arbiter.test", "Boss", Role.manager)
    open_one = _ticket(now, lena, "Open")
    auto = _ticket(now, lena, "Agent answered")
    auto.status = TicketStatus.resolved_by_agent
    db.add_all([open_one, auto])
    await db.commit()

    await _login(client, lena.email)
    titles = [t["title"] for t in (await client.get("/api/tickets")).json()]
    assert titles == ["Open"]
    assert (await client.get(f"/api/tickets/{auto.id}")).status_code == 404

    await _login(client, boss.email)
    titles = sorted(t["title"] for t in (await client.get("/api/tickets")).json())
    assert titles == ["Agent answered", "Open"]
    assert (await client.get(f"/api/tickets/{auto.id}")).status_code == 200


async def test_a_resolved_ticket_conversation_takes_no_writes(client, db, now):
    await import_arbio(db, load_arbio("data/arbio"))
    boss = await _user(db, "boss@arbiter.test", "Boss", Role.manager)
    done = _ticket(now, boss, "Done")
    done.status = TicketStatus.resolved
    conversation = Conversation(reservation_id="rsv-3eeb36b503f1", language="en")
    db.add(conversation)
    await db.flush()
    done.conversation_id = conversation.id
    db.add(done)
    await db.commit()

    await _login(client, boss.email)
    assert (await client.get(f"/api/tickets/{done.id}/conversation")).status_code == 200
    assert (await client.post(f"/api/tickets/{done.id}/takeover")).status_code == 409
    sent = await client.post(f"/api/tickets/{done.id}/messages", json={"text": "hi"})
    assert sent.status_code == 409
    steer = await client.post(f"/api/tickets/{done.id}/steer", json={"text": "x"})
    assert steer.status_code == 409
