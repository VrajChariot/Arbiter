import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import (
    Guest,
    Reservation,
    TaskRow,
    Ticket,
    TicketEventRow,
    TicketReservation,
    TicketUnit,
    Unit,
)
from app.adapters.db.ticket_store import PostgresTicketStore
from app.domain.enums import FINISHED_TASK_STATUSES, TicketEventKind
from app.domain.playbook import Playbook
from app.domain.tasks import Case, owner_line
from app.domain.ticket_views import (
    EventView,
    LlmUsage,
    TaskCounts,
    TaskView,
    TicketDetail,
    TicketSummary,
)


async def _names(
    db: AsyncSession, ticket_ids: list[uuid.UUID]
) -> tuple[dict[uuid.UUID, list[str]], dict[uuid.UUID, list[str]]]:
    """Unit names and guest names per ticket, in two queries for any number of tickets."""
    units: dict[uuid.UUID, list[str]] = defaultdict(list)
    guests: dict[uuid.UUID, list[str]] = defaultdict(list)
    if not ticket_ids:
        return units, guests
    unit_rows = await db.execute(
        sa.select(TicketUnit.ticket_id, Unit.name)
        .join(Unit, Unit.id == TicketUnit.unit_id)
        .where(TicketUnit.ticket_id.in_(ticket_ids))
        .order_by(Unit.name)
    )
    for ticket_id, name in unit_rows:
        units[ticket_id].append(name)
    guest_rows = await db.execute(
        sa.select(TicketReservation.ticket_id, Guest.name)
        .join(Reservation, Reservation.id == TicketReservation.reservation_id)
        .join(Guest, Guest.id == Reservation.guest_id)
        .where(TicketReservation.ticket_id.in_(ticket_ids))
        .order_by(Guest.name)
    )
    for ticket_id, name in guest_rows:
        if name not in guests[ticket_id]:
            guests[ticket_id].append(name)
    return units, guests


def _with_guest_owner(case: Case, guests: list[str]) -> Case:
    return case.model_copy(update={"guest_owner_name": guests[0] if guests else None})


def _counts(case: Case) -> TaskCounts:
    done = sum(1 for t in case.tasks if t.status in FINISHED_TASK_STATUSES)
    return TaskCounts(open=len(case.tasks) - done, done=done)


def _summary(
    case: Case,
    *,
    updated_at: datetime,
    units: list[str],
    guests: list[str],
    team_names: dict[str, str],
) -> TicketSummary:
    return TicketSummary(
        id=str(case.id),
        number=case.number,
        title=case.title,
        status=case.status,
        priority=case.priority,
        team=case.team,
        owner_line=owner_line(_with_guest_owner(case, guests), team_names),
        unit_names=units,
        guest_names=guests,
        task_counts=_counts(case),
        updated_at=updated_at,
    )


async def list_tickets(db: AsyncSession, playbook: Playbook) -> list[TicketSummary]:
    store = PostgresTicketStore(db)
    cases = await store.list_cases()
    ids = [c.id for c in cases]
    rows = await db.execute(sa.select(Ticket.id, Ticket.updated_at).where(Ticket.id.in_(ids)))
    updated: dict[uuid.UUID, datetime] = {row.id: row.updated_at for row in rows}
    units, guests = await _names(db, ids)
    team_names = {t.id: t.name for t in playbook.teams}
    return [
        _summary(
            c,
            updated_at=updated[c.id],
            units=units[c.id],
            guests=guests[c.id],
            team_names=team_names,
        )
        for c in cases
    ]


async def get_ticket(
    db: AsyncSession, ticket_id: uuid.UUID, playbook: Playbook
) -> TicketDetail | None:
    store = PostgresTicketStore(db)
    case = await store.get_case(ticket_id)
    if case is None:
        return None
    ticket = await db.get(Ticket, ticket_id)
    if ticket is None:
        return None
    units, guests = await _names(db, [ticket_id])
    team_names = {t.id: t.name for t in playbook.teams}
    summary = _summary(
        case,
        updated_at=ticket.updated_at,
        units=units[ticket_id],
        guests=guests[ticket_id],
        team_names=team_names,
    )

    task_rows = (
        (
            await db.execute(
                sa.select(TaskRow).where(TaskRow.ticket_id == ticket_id).order_by(TaskRow.seq)
            )
        )
        .scalars()
        .all()
    )
    tasks = [
        TaskView(
            id=str(t.id),
            seq=t.seq,
            team=t.team,
            kind=t.kind,
            title=t.title,
            status=t.status,
            assignee_name=t.assignee_name,
            due_at=t.due_at,
            waiting_on=t.waiting_on,
            blocks_closure=t.blocks_closure,
        )
        for t in task_rows
    ]

    event_rows = (
        (
            await db.execute(
                sa.select(TicketEventRow)
                .where(TicketEventRow.ticket_id == ticket_id)
                .order_by(TicketEventRow.at, TicketEventRow.id)
            )
        )
        .scalars()
        .all()
    )
    events = [
        EventView(at=e.at, kind=e.kind, actor=e.actor, cause=e.cause, data=e.data or {})
        for e in event_rows
    ]
    llm = _llm_usage(event_rows)

    state = ticket.state or {}
    return TicketDetail(
        **summary.model_dump(),
        summary=case.problem,
        what=state.get("what", ""),
        why=state.get("why", ""),
        resolution_note=case.resolution_note,
        tasks=tasks,
        events=events,
        llm=llm,
    )


def _llm_usage(events: Sequence[TicketEventRow]) -> LlmUsage:
    turns = [e.data or {} for e in events if e.kind is TicketEventKind.agent_turn]
    return LlmUsage(
        calls=len(turns),
        input_tokens=sum(int(t.get("input_tokens") or 0) for t in turns),
        output_tokens=sum(int(t.get("output_tokens") or 0) for t in turns),
        latency_ms_total=sum(int(t.get("latency_ms") or 0) for t in turns),
    )

