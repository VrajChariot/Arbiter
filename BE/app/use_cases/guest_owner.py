"""Guest-communication ownership: each guest ticket goes to one specialist, who alone sees it.

Assignment picks the guest-comms specialist with the fewest open tickets. Ties go to the one
assigned least recently, then to name order. Managers see every ticket and are never assigned.
"""

import logging
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import Ticket, TicketEventRow, TicketReservation, User
from app.domain.auth import Role
from app.domain.enums import CLOSED_STATUSES, EventActor, TicketEventKind
from app.ports.notifier import NotificationIn

GUEST_COMMS = "guest_comms"

log = logging.getLogger(__name__)

_NEVER = datetime.min.replace(tzinfo=UTC)


async def _lock_assignment(db: AsyncSession) -> None:
    """Serialises assignment so two turns cannot pick the same person against the same load."""
    await db.execute(sa.text("SELECT pg_advisory_xact_lock(hashtext('guest_owner_assign'))"))


async def _guest_comms_users(db: AsyncSession) -> list[User]:
    rows = await db.execute(
        sa.select(User)
        .where(User.role == Role.specialist, User.team == GUEST_COMMS)
        .order_by(User.name)
    )
    return list(rows.scalars().all())


async def _loads(
    db: AsyncSession, user_ids: list[uuid.UUID]
) -> tuple[dict[uuid.UUID, int], dict[uuid.UUID, datetime]]:
    """Open-ticket count and most recent ticket creation per owner, in two queries."""
    load: dict[uuid.UUID, int] = {uid: 0 for uid in user_ids}
    last: dict[uuid.UUID, datetime] = {}
    if not user_ids:
        return load, last
    open_rows = await db.execute(
        sa.select(Ticket.guest_owner_user_id, sa.func.count())
        .where(
            Ticket.guest_owner_user_id.in_(user_ids),
            Ticket.status.notin_(list(CLOSED_STATUSES)),
            sa.func.coalesce(Ticket.case_type, "") != "unit_fix",  # follows its guest ticket
        )
        .group_by(Ticket.guest_owner_user_id)
    )
    for uid, count in open_rows:
        if uid is not None:
            load[uid] = count
    recent_rows = await db.execute(
        sa.select(Ticket.guest_owner_user_id, sa.func.max(Ticket.created_at))
        .where(Ticket.guest_owner_user_id.in_(user_ids))
        .group_by(Ticket.guest_owner_user_id)
    )
    for uid, created in recent_rows:
        if uid is not None and created is not None:
            last[uid] = created
    return load, last


async def assign_guest_owners(
    db: AsyncSession, ticket_ids: list[uuid.UUID], *, now: datetime
) -> list[NotificationIn]:
    """Assigns an owner to each open, unassigned, reservation-linked ticket. Returns the
    notifications the caller must record and deliver after commit."""
    if not ticket_ids:
        return []
    await _lock_assignment(db)
    rows = await db.execute(
        sa.select(Ticket)
        .where(
            Ticket.id.in_(ticket_ids),
            Ticket.guest_owner_user_id.is_(None),
            Ticket.status.notin_(list(CLOSED_STATUSES)),
            sa.exists().where(TicketReservation.ticket_id == Ticket.id),
        )
        .order_by(Ticket.number)
    )
    tickets = list(rows.scalars().all())
    if not tickets:
        return []

    candidates = await _guest_comms_users(db)
    if not candidates:
        log.warning("no guest-communication specialist to own %d ticket(s)", len(tickets))
        return []

    load, last = await _loads(db, [u.id for u in candidates])
    notifications: list[NotificationIn] = []
    for ticket in tickets:
        best = min(candidates, key=lambda u: (load[u.id], last.get(u.id, _NEVER), u.name))
        open_count = load[best.id]
        ticket.guest_owner_user_id = best.id
        db.add(
            TicketEventRow(
                ticket_id=ticket.id,
                at=now,
                actor=EventActor.system,
                kind=TicketEventKind.assigned,
                cause=f"Assigned to {best.name}: fewest open tickets ({open_count})",
                data={
                    "role": "guest_owner",
                    "user_id": str(best.id),
                    "open_tickets": open_count,
                    "loads": {u.name: load[u.id] for u in candidates},
                },
            )
        )
        load[best.id] += 1
        last[best.id] = now
        notifications.append(
            NotificationIn(
                user_id=best.id,
                kind="ticket_assigned",
                title=f"New ticket for you: ARB-{ticket.number}",
                body=ticket.title,
                link=f"/tickets/{ticket.id}",
                ticket_id=ticket.id,
                email=False,
                recipient_email=best.email,
            )
        )
    await db.flush()
    return notifications


async def staff_recipients_for_ticket(
    db: AsyncSession, ticket_id: uuid.UUID, *, include_managers: bool
) -> list[User]:
    """Who should hear about a ticket: its guest owner, or every guest-comms specialist when it
    has none. Managers are added when asked. Ordered by name, each person once."""
    ticket = await db.get(Ticket, ticket_id)
    people: dict[uuid.UUID, User] = {}
    if ticket is not None and ticket.guest_owner_user_id is not None:
        owner = await db.get(User, ticket.guest_owner_user_id)
        if owner is not None:
            people[owner.id] = owner
    else:
        for user in await _guest_comms_users(db):
            people[user.id] = user
    if include_managers:
        managers = await db.execute(sa.select(User).where(User.role == Role.manager))
        for user in managers.scalars().all():
            people[user.id] = user
    return sorted(people.values(), key=lambda u: u.name)
