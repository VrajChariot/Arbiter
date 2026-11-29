import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.adapters.db.models import (
    Conversation,
    Guest,
    Message,
    Reservation,
    Ticket,
    TicketEventRow,
    TicketReservation,
    TicketUnit,
    Unit,
    UnitHold,
    User,
)
from app.adapters.db.ticket_store import PostgresTicketStore
from app.agent.decision import HandoffCard
from app.domain.chat import GuestCaseStatus, GuestCaseSummary, GuestTicket
from app.domain.enums import (
    CLOSED_STATUSES,
    ConversationOwner,
    MessageRole,
    TicketEventKind,
    TicketStatus,
)
from app.domain.playbook import Playbook
from app.domain.tasks import Case, lead_task, owner_line
from app.domain.ticket_views import (
    AssignmentView,
    ChildTicketView,
    EventView,
    LlmUsage,
    TaskCounts,
    TaskView,
    TicketDetail,
    TicketIssueView,
    TicketSummary,
    UnitHoldView,
)

_GUEST_TEAM_LABEL: dict[str, dict[str, str]] = {
    "en": {
        "maintenance": "Our maintenance team is handling the repair",
        "property_management": "Our local property team is coordinating this",
        "cleaning": "Our housekeeping team is on it",
        "field_ops": "Our local team on site is handling this",
        "guest_experience": "A guest experience colleague is reviewing your case",
        "central_ops": "Our reservations team is checking availability",
        "finops": "Our billing team is checking this",
        "guest_comms": "A colleague from guest support will follow up here",
    },
    "de": {
        "maintenance": "Unser Technikteam kümmert sich um die Reparatur",
        "property_management": "Unser lokales Property-Team koordiniert das",
        "cleaning": "Unser Reinigungsteam kümmert sich darum",
        "field_ops": "Unser Team vor Ort kümmert sich darum",
        "guest_experience": "Ein Kollege aus dem Guest-Experience-Team prüft deinen Fall",
        "central_ops": "Unser Reservierungsteam prüft die Verfügbarkeit",
        "finops": "Unser Abrechnungsteam prüft das",
        "guest_comms": "Ein Kollege aus der Gästebetreuung meldet sich hier bei dir",
    },
}

_GUEST_RESOLVED_LINE = {
    "en": "Answered and resolved for your stay",
    "de": "Für deinen Aufenthalt beantwortet und erledigt",
}

_GUEST_PROPOSED_CLOSE_LINE = {
    "en": "Marked as fixed — our team is closing this out",
    "de": "Als erledigt vermerkt — unser Team schließt den Fall ab",
}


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


def _counts(case: Case) -> TaskCounts:
    done = sum(1 for t in case.tasks if not t.is_open)
    return TaskCounts(open=len(case.tasks) - done, done=done)


@dataclass(frozen=True)
class _Ownership:
    """Who a ticket belongs to and what its chat needs, for the board and the ticket header."""

    guest_owner_id: str | None = None
    guest_owner_name: str | None = None
    unit_ids: list[str] = field(default_factory=list)
    attention: str | None = None
    chat_owner: Literal["agent", "human"] | None = None
    chat_owner_name: str | None = None
    guest_title: str | None = None
    conversation_id: str | None = None


async def _ownership(db: AsyncSession, ticket_ids: list[uuid.UUID]) -> dict[uuid.UUID, _Ownership]:
    """Guest contact, chat owner and unit ids per ticket, in a fixed number of queries."""
    out = {tid: _Ownership() for tid in ticket_ids}
    if not ticket_ids:
        return out
    guest_owner = aliased(User)
    chat_owner = aliased(User)
    rows = await db.execute(
        sa.select(
            Ticket.id,
            Ticket.guest_owner_user_id,
            guest_owner.name,
            Conversation.owner,
            Conversation.attention_reason,
            chat_owner.name,
            Ticket.guest_title,
            Ticket.conversation_id,
        )
        .outerjoin(guest_owner, guest_owner.id == Ticket.guest_owner_user_id)
        .outerjoin(Conversation, Conversation.id == Ticket.conversation_id)
        .outerjoin(chat_owner, chat_owner.id == Conversation.owner_user_id)
        .where(Ticket.id.in_(ticket_ids))
    )
    for tid, owner_id, owner_name, conv_owner, attention, chat_name, guest_title, conv_id in rows:
        out[tid] = _Ownership(
            guest_owner_id=str(owner_id) if owner_id else None,
            guest_owner_name=owner_name,
            attention=attention,
            chat_owner=(
                None
                if conv_owner is None
                else ("human" if conv_owner == ConversationOwner.human else "agent")
            ),
            chat_owner_name=chat_name,
            guest_title=guest_title,
            conversation_id=str(conv_id) if conv_id else None,
        )
    unit_rows = await db.execute(
        sa.select(TicketUnit.ticket_id, TicketUnit.unit_id)
        .where(TicketUnit.ticket_id.in_(ticket_ids))
        .order_by(TicketUnit.unit_id)
    )
    for tid, unit_id in unit_rows:
        out[tid].unit_ids.append(str(unit_id))
    return out


def _summary(
    case: Case,
    *,
    units: list[str],
    guests: list[str],
    team_names: dict[str, str],
    issues: list[TicketIssueView],
    now: datetime,
    ownership: _Ownership,
) -> TicketSummary:
    if case.updated_at is None:
        raise ValueError(f"case {case.number} was loaded without updated_at")
    return TicketSummary(
        id=str(case.id),
        number=case.number,
        title=case.title,
        status=case.status,
        priority=case.priority,
        team=case.team,
        owner_line=owner_line(case, team_names),
        unit_names=units,
        guest_names=guests,
        task_counts=_counts(case),
        updated_at=case.updated_at,
        unit_held=case.has_active_hold,
        lead_assignee_id=(
            str(lead.assignee_user_id)
            if (lead := lead_task(case)) and lead.assignee_user_id
            else None
        ),
        issues=issues,
        overdue=any(t.is_open and t.due_at and t.due_at < now for t in case.tasks),
        guest_owner_id=ownership.guest_owner_id,
        guest_owner_name=ownership.guest_owner_name,
        unit_ids=ownership.unit_ids,
        attention=ownership.attention,
        chat_owner=ownership.chat_owner,
        chat_owner_name=ownership.chat_owner_name,
        guest_title=ownership.guest_title,
    )


async def _issues(
    db: AsyncSession, ticket_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[TicketIssueView]]:
    """Check flags per ticket, from the persisted check_flag events, in one query."""
    out: dict[uuid.UUID, list[TicketIssueView]] = defaultdict(list)
    if not ticket_ids:
        return out
    rows = await db.execute(
        sa.select(TicketEventRow.ticket_id, TicketEventRow.cause, TicketEventRow.data)
        .where(
            TicketEventRow.ticket_id.in_(ticket_ids),
            TicketEventRow.kind == TicketEventKind.check_flag,
        )
        .order_by(TicketEventRow.seq)
    )
    for ticket_id, message, data in rows:
        out[ticket_id].append(
            TicketIssueView(code=str((data or {}).get("code", "")), message=message or "")
        )
    return out


async def list_tickets(
    db: AsyncSession,
    playbook: Playbook,
    *,
    now: datetime,
    guest_owner_user_id: uuid.UUID | None,
) -> list[TicketSummary]:
    """Every open case and the most recent closed ones (the store decides the cap).

    `guest_owner_user_id` narrows the list to one guest contact; `None` lists every ticket.
    """
    cases = await PostgresTicketStore(db).list_cases()
    ownership = await _ownership(db, [c.id for c in cases])
    if guest_owner_user_id is not None:
        # Tickets the agent closed on its own are for managers to audit, not for a specialist.
        cases = [
            c
            for c in cases
            if ownership[c.id].guest_owner_id == str(guest_owner_user_id)
            and c.status is not TicketStatus.resolved_by_agent
        ]
    ids = [c.id for c in cases]
    units, guests = await _names(db, ids)
    issues = await _issues(db, ids)
    team_names = {t.id: t.name for t in playbook.teams}
    return [
        _summary(
            c,
            units=units[c.id],
            guests=guests[c.id],
            team_names=team_names,
            issues=issues[c.id],
            now=now,
            ownership=ownership[c.id],
        )
        for c in cases
    ]


async def get_ticket(
    db: AsyncSession, ticket_id: uuid.UUID, playbook: Playbook, *, now: datetime
) -> TicketDetail | None:
    case = await PostgresTicketStore(db).get_case(ticket_id)
    if case is None:
        return None
    ticket = await db.get(Ticket, ticket_id)
    if ticket is None:
        return None
    units, guests = await _names(db, [ticket_id])
    team_names = {t.id: t.name for t in playbook.teams}
    issues = await _issues(db, [ticket_id])
    ownership = await _ownership(db, [ticket_id])
    summary = _summary(
        case,
        units=units[ticket_id],
        guests=guests[ticket_id],
        team_names=team_names,
        issues=issues[ticket_id],
        now=now,
        ownership=ownership[ticket_id],
    )
    event_rows = (
        (
            await db.execute(
                sa.select(TicketEventRow)
                .where(TicketEventRow.ticket_id == ticket_id)
                .order_by(TicketEventRow.seq)
            )
        )
        .scalars()
        .all()
    )
    last_notes: dict[uuid.UUID, str] = {}
    for e in event_rows:  # seq order: the newest note per task wins
        note = (e.data or {}).get("note")
        if e.task_id is not None and isinstance(note, str) and note:
            last_notes[e.task_id] = note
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
            last_note=last_notes.get(t.id),
        )
        for t in case.tasks
    ]
    events = [
        EventView(at=e.at, kind=e.kind, actor=e.actor, cause=e.cause, data=e.data or {})
        for e in event_rows
    ]
    llm = _llm_usage(event_rows)

    handoff_card: HandoffCard | None = None
    if ticket.conversation_id is not None:
        conv = await db.get(Conversation, ticket.conversation_id)
        if conv is not None and conv.handoff_card:
            handoff_card = HandoffCard.model_validate(conv.handoff_card)

    hold_rows = (
        (
            await db.execute(
                sa.select(UnitHold)
                .where(UnitHold.ticket_id == ticket_id)
                .order_by(UnitHold.placed_at)
            )
        )
        .scalars()
        .all()
    )
    unit_holds = [
        UnitHoldView(
            id=str(h.id),
            unit_id=h.unit_id,
            kind=h.kind,
            reason=h.reason,
            status=h.status,
            placed_at=h.placed_at,
            release_proposed_at=h.release_proposed_at,
            released_at=h.released_at,
            release_note=h.release_note,
        )
        for h in hold_rows
    ]
    case_type = playbook.case(case.case_type) if case.case_type else None
    team_reason = (
        f"Playbook: {case_type.name} goes to {team_names.get(case.team, case.team)}."
        if case_type is not None
        else "No case type yet: Guest Communication keeps it."
    )
    guest_owner_reason = next(
        (
            e.cause
            for e in reversed(event_rows)
            if e.kind is TicketEventKind.assigned and (e.data or {}).get("role") == "guest_owner"
        ),
        None,
    )
    parent = await db.get(Ticket, ticket.parent_id) if ticket.parent_id else None
    child_rows = (
        (
            await db.execute(
                sa.select(Ticket).where(Ticket.parent_id == ticket_id).order_by(Ticket.number)
            )
        )
        .scalars()
        .all()
    )
    state = ticket.state or {}
    return TicketDetail(
        **summary.model_dump(),
        summary=case.problem,
        what=state.get("what", ""),
        why=state.get("why", ""),
        resolution_note=case.resolution_note,
        handoff_card=handoff_card,
        tasks=tasks,
        events=events,
        unit_holds=unit_holds,
        llm=llm,
        assignment=AssignmentView(
            team=case.team,
            team_name=team_names.get(case.team, case.team),
            team_reason=team_reason,
            guest_owner_name=summary.guest_owner_name,
            guest_owner_reason=guest_owner_reason,
        ),
        parent_id=str(ticket.parent_id) if ticket.parent_id else None,
        parent_number=parent.number if parent else None,
        conversation_id=ownership[ticket_id].conversation_id,
        children=[
            ChildTicketView(id=str(c.id), number=c.number, title=c.title, status=c.status)
            for c in child_rows
        ],
    )


def _guest_status(status: TicketStatus) -> GuestCaseStatus:
    if status in CLOSED_STATUSES:
        return "resolved"
    if status is TicketStatus.close_proposed or status is TicketStatus.in_progress:
        return "in_progress"
    if status is TicketStatus.waiting:
        return "waiting"
    return "open"


def _guest_next_step(ticket: Ticket, lang: str) -> str:
    loc = "de" if lang == "de" else "en"
    if ticket.status in CLOSED_STATUSES:
        return _GUEST_RESOLVED_LINE[loc]
    if ticket.status is TicketStatus.close_proposed:
        return _GUEST_PROPOSED_CLOSE_LINE[loc]
    labels = _GUEST_TEAM_LABEL[loc]
    return labels.get(ticket.team, labels["guest_comms"])


async def list_guest_cases(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    messages: Sequence[Message],
    language: str,
) -> list[GuestCaseSummary]:
    """Guest-facing cards for a thread: its own request and any raised by an agent reply here."""
    conversation = await db.get(Conversation, conversation_id)
    if conversation is None:
        return []
    anchor_by_ticket: dict[str, str] = {}
    raised: list[uuid.UUID] = []
    last_agent_id: str | None = None
    for m in messages:
        if m.role is MessageRole.agent:
            last_agent_id = str(m.id)
            for tid_str in (m.llm_meta or {}).get("ticket_ids") or []:
                anchor_by_ticket.setdefault(str(tid_str), str(m.id))
                raised.append(uuid.UUID(str(tid_str)))
    in_reservation = sa.select(TicketReservation.ticket_id).where(
        TicketReservation.reservation_id == conversation.reservation_id
    )
    tickets = (
        (
            await db.execute(
                sa.select(Ticket)
                .where(
                    sa.or_(Ticket.conversation_id == conversation_id, Ticket.id.in_(raised)),
                    Ticket.id.in_(in_reservation),
                )
                .order_by(Ticket.number)
            )
        )
        .scalars()
        .all()
    )
    if not tickets:
        return []

    update_counts: dict[uuid.UUID, int] = defaultdict(int)
    event_counts = await db.execute(
        sa.select(TicketEventRow.ticket_id, sa.func.count())
        .where(
            TicketEventRow.ticket_id.in_([t.id for t in tickets]),
            TicketEventRow.kind.in_(
                (
                    TicketEventKind.created,
                    TicketEventKind.updated,
                    TicketEventKind.fix_confirmed,
                    TicketEventKind.close_proposed,
                    TicketEventKind.closed,
                    TicketEventKind.reopened,
                )
            ),
        )
        .group_by(TicketEventRow.ticket_id)
    )
    for tid, cnt in event_counts:
        update_counts[tid] = cnt

    out: list[GuestCaseSummary] = []
    for t in tickets:
        state = t.state or {}
        what = state.get("what") or t.problem or t.title
        out.append(
            GuestCaseSummary(
                id=str(t.id),
                ticket_id=str(t.id),
                number=t.number,
                what=what,
                next_step=_guest_next_step(t, language),
                status=_guest_status(t.status),
                anchor_message_id=anchor_by_ticket.get(str(t.id), last_agent_id),
                updated_at=t.updated_at,
                update_count=max(1, update_counts[t.id]),
            )
        )
    return out


async def list_guest_tickets(
    db: AsyncSession, reservation_id: str, *, ticket_id: uuid.UUID | None = None
) -> list[GuestTicket]:
    """The reservation's threads as guest requests: open ones first, then newest first."""
    in_thread = sa.select(Conversation.id).where(Conversation.reservation_id == reservation_id)
    in_reservation = sa.select(TicketReservation.ticket_id).where(
        TicketReservation.reservation_id == reservation_id
    )
    query = sa.select(Ticket).where(
        Ticket.conversation_id.in_(in_thread), Ticket.id.in_(in_reservation)
    )
    if ticket_id is not None:
        query = query.where(Ticket.id == ticket_id)
    query = query.order_by(
        sa.case((Ticket.status.in_(list(CLOSED_STATUSES)), 1), else_=0),
        Ticket.updated_at.desc(),
    )
    tickets = list((await db.execute(query)).scalars().all())
    if not tickets:
        return []
    latest = await db.execute(
        sa.select(Message.conversation_id, Message.text)
        .where(Message.conversation_id.in_(in_thread), Message.role != MessageRole.system)
        .distinct(Message.conversation_id)
        .order_by(Message.conversation_id, Message.at.desc(), Message.seq.desc())
    )
    last_text: dict[uuid.UUID | None, str] = {cid: text for cid, text in latest.all()}
    return [
        GuestTicket(
            id=str(t.id),
            number=t.number,
            title=t.guest_title or t.title,
            status=_guest_status(t.status),
            updated_at=t.updated_at,
            last_message=last_text.get(t.conversation_id),
        )
        for t in tickets
    ]


def _llm_usage(events: Sequence[TicketEventRow]) -> LlmUsage:
    """Totals over every model call on the case: guest agent turns and triage calls."""
    calls = [
        e.data or {}
        for e in events
        if e.kind in (TicketEventKind.agent_turn, TicketEventKind.triage)
    ]
    costs = [c["cost_usd"] for c in calls if c.get("cost_usd") is not None]
    return LlmUsage(
        calls=sum(int(c.get("calls") or 1) for c in calls),
        input_tokens=sum(int(c.get("input_tokens") or 0) for c in calls),
        output_tokens=sum(int(c.get("output_tokens") or 0) for c in calls),
        latency_ms_total=sum(int(c.get("latency_ms") or 0) for c in calls),
        cost_usd=round(sum(costs), 10) if costs else None,
    )
