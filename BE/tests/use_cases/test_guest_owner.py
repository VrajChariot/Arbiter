from datetime import timedelta

import sqlalchemy as sa

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db.models import Ticket, TicketEventRow, TicketReservation, User
from app.auth.passwords import hash_password
from app.domain.auth import Role
from app.domain.enums import (
    CreatedBy,
    Priority,
    Scope,
    TicketEventKind,
    TicketStatus,
)
from app.use_cases.guest_owner import assign_guest_owners

RSV = "rsv-3eeb36b503f1"


async def _specialist(db, name: str) -> User:
    user = User(
        email=f"{name.lower()}@arbio.example",
        name=name,
        role=Role.specialist,
        team="guest_comms",
        password_hash=hash_password("correct horse battery"),
    )
    db.add(user)
    await db.flush()
    return user


def _ticket(now, *, owner=None, status=TicketStatus.open, created_at=None) -> Ticket:
    return Ticket(
        title="Open ticket",
        scope=Scope.unit,
        status=status,
        team="guest_comms",
        priority=Priority.high,
        created_by=CreatedBy.agent,
        guest_owner_user_id=owner.id if owner else None,
        created_at=created_at or now,
        updated_at=now,
    )


async def _reservation_ticket(db, now, *, status=TicketStatus.open) -> Ticket:
    ticket = _ticket(now, status=status)
    db.add(ticket)
    await db.flush()
    db.add(TicketReservation(ticket_id=ticket.id, reservation_id=RSV))
    await db.commit()
    return ticket


async def test_new_ticket_goes_to_least_loaded_specialist(db, now):
    await import_arbio(db, load_arbio("data/arbio"))
    busy = await _specialist(db, "Busy")
    idle = await _specialist(db, "Idle")
    middle = await _specialist(db, "Middle")
    for _ in range(2):
        db.add(_ticket(now, owner=busy))
    db.add(_ticket(now, owner=middle))
    await db.commit()

    ticket = await _reservation_ticket(db, now)
    notices = await assign_guest_owners(db, [ticket.id], now=now)
    await db.commit()

    await db.refresh(ticket)
    assert ticket.guest_owner_user_id == idle.id
    assert [n.user_id for n in notices] == [idle.id]
    assert notices[0].kind == "ticket_assigned"
    assert notices[0].link == f"/tickets/{ticket.id}"

    event = (
        await db.execute(
            sa.select(TicketEventRow).where(
                TicketEventRow.ticket_id == ticket.id,
                TicketEventRow.kind == TicketEventKind.assigned,
            )
        )
    ).scalar_one()
    assert event.data["role"] == "guest_owner"
    assert event.data["open_tickets"] == 0


async def test_tie_goes_to_least_recently_assigned(db, now):
    await import_arbio(db, load_arbio("data/arbio"))
    recent = await _specialist(db, "Recent")
    older = await _specialist(db, "Older")
    # Both have zero open tickets; their last assignment decides.
    db.add(
        _ticket(
            now,
            owner=recent,
            status=TicketStatus.resolved,
            created_at=now - timedelta(hours=1),
        )
    )
    db.add(
        _ticket(
            now,
            owner=older,
            status=TicketStatus.resolved,
            created_at=now - timedelta(hours=2),
        )
    )
    await db.commit()

    ticket = await _reservation_ticket(db, now)
    await assign_guest_owners(db, [ticket.id], now=now)
    await db.commit()

    await db.refresh(ticket)
    assert ticket.guest_owner_user_id == older.id


async def test_closed_ticket_gets_no_owner(db, now):
    await import_arbio(db, load_arbio("data/arbio"))
    await _specialist(db, "Idle")
    ticket = await _reservation_ticket(db, now, status=TicketStatus.resolved)

    notices = await assign_guest_owners(db, [ticket.id], now=now)
    await db.commit()

    await db.refresh(ticket)
    assert ticket.guest_owner_user_id is None
    assert notices == []
