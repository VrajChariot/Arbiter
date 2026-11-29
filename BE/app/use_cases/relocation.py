"""Relocation (plan C.9): offer one replacement, move on the guest's yes, tell the team.

Flow: the turn that sets `needs_relocation` opens an offer (a replacement hold, a defect hold on
the flat the guest is in, and one offer text). The guest's yes on the next turn moves the
reservation, releases the replacement hold, sends new check-in details and opens follow-up tasks.
Anything a guard or the playbook's `require_person` rule stops becomes a handoff."""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.booking import PostgresBooking
from app.adapters.db.models import Ticket, TicketEventRow, UnitHold
from app.adapters.db.ticket_store import PostgresTicketStore
from app.adapters.db.unit_availability import PostgresUnitAvailability
from app.agent.decision import AgentDecision, HandoffCard
from app.agent.guard import reply_problem
from app.agent.unit_facts import compact_unit_facts
from app.domain.availability import unit_state
from app.domain.enums import (
    CreatedBy,
    EventActor,
    HoldKind,
    HoldPlacer,
    HoldStatus,
    Priority,
    TaskKind,
    TicketEventKind,
)
from app.domain.playbook import Playbook
from app.domain.reconcile import AddTask, Command
from app.domain.relocation import (
    GUARD_DOWNGRADE,
    GUARD_NO_FIT,
    Stay,
    choose,
    guard_reasons,
)
from app.domain.tasks import TaskSpec
from app.ports.availability import HoldExists
from app.ports.booking import BookingError
from app.ports.notifier import NotificationIn, Notifier, PendingDelivery
from app.use_cases.assign import assign_tasks
from app.use_cases.guest_owner import staff_recipients_for_ticket

REASON_TEXT = {
    GUARD_NO_FIT: "no replacement fits the same guests and beds",
    "group_split": "the same guest holds a stay in another flat, so a move would split the group",
    "arrival_within_48h": "arrival is within 48 hours, a move could be treated as a cancellation",
    GUARD_DOWNGRADE: "the replacement is a downgrade and the guest did not explicitly accept it",
}


@dataclass
class RelocationOutcome:
    reply_text: str | None = None  # replaces the agent's reply for this turn
    handoff_reason: str | None = None
    handoff_card: HandoffCard | None = None
    extra_texts: list[str] = field(default_factory=list)  # further agent messages, in order
    deliveries: list[PendingDelivery] = field(default_factory=list)


def _text(table: dict[str, str], language: str) -> str:
    return table.get(language) or table["en"]


def _offer_text(playbook: Playbook, language: str, unit_name: str, downgrade: bool) -> str:
    sentence = _text(playbook.relocation.offer, language).format(unit=unit_name)
    if downgrade:
        sentence = f"{sentence} {_text(playbook.relocation.downgrade, language)}"
    return sentence


async def _pending(db: AsyncSession, reservation_id: str) -> Ticket | None:
    return (
        (
            await db.execute(
                sa.select(Ticket).where(
                    Ticket.state["relocation"]["status"].astext == "offered",
                    Ticket.state["relocation"]["reservation_id"].astext == reservation_id,
                )
            )
        )
        .scalars()
        .first()
    )


def _set_relocation(ticket: Ticket, **values: Any) -> None:
    current = dict((ticket.state or {}).get("relocation") or {})
    current.update(values)
    ticket.state = {**(ticket.state or {}), "relocation": current}


def _person(
    ticket: Ticket | None,
    reason: str,
    problem: str,
    recommendation: str,
    *,
    tried: str,
) -> RelocationOutcome:
    if ticket is not None:
        _set_relocation(ticket, status="needs_person", reason=reason)
    return RelocationOutcome(
        handoff_reason=f"Needs a person: {reason}",
        handoff_card=HandoffCard(problem=problem, tried=tried, recommendation=recommendation),
    )


async def _case_for(db: AsyncSession, ticket_ids: list[uuid.UUID]) -> Ticket | None:
    if not ticket_ids:
        return None
    rows = (await db.execute(sa.select(Ticket).where(Ticket.id.in_(ticket_ids)))).scalars().all()
    by_id = {t.id: t for t in rows}
    for tid in ticket_ids:
        ticket = by_id.get(tid)
        if ticket is not None and ticket.case_type is not None:
            return ticket
    return None


async def relocation_turn(
    db: AsyncSession,
    *,
    playbook: Playbook,
    reservation_id: str,
    language: str,
    decision: AgentDecision | None,
    ticket_ids: list[uuid.UUID],
    store: PostgresTicketStore,
    notifier: Notifier | None,
    now: datetime,
) -> RelocationOutcome | None:
    """One guest turn through the relocation flow. None when the turn does not touch relocation."""
    if decision is None:
        return None
    pending = await _pending(db, reservation_id)
    if pending is not None:
        if decision.relocation_accepted:
            return await _execute(
                db,
                pending,
                playbook=playbook,
                reservation_id=reservation_id,
                decision=decision,
                store=store,
                notifier=notifier,
                now=now,
                language=language,
            )
        return _person(
            pending,
            "the guest did not accept the offer or the answer is unclear",
            "The guest did not clearly accept the relocation offer.",
            "Read the conversation and decide the next step; the replacement stays on hold.",
            tried="Offered one replacement; the guest did not say yes.",
        )
    if not decision.needs_relocation:
        return None
    return await _offer(
        db,
        playbook=playbook,
        reservation_id=reservation_id,
        language=language,
        ticket_ids=ticket_ids,
        now=now,
    )


async def _offer(
    db: AsyncSession,
    *,
    playbook: Playbook,
    reservation_id: str,
    language: str,
    ticket_ids: list[uuid.UUID],
    now: datetime,
) -> RelocationOutcome:
    ticket = await _case_for(db, ticket_ids)
    if ticket is None:
        return _person(
            None,
            "no case to attach the relocation to",
            "The guest needs to move flats but no case was opened.",
            "Open the case and offer a replacement.",
            tried="Nothing offered yet.",
        )
    if (ticket.state or {}).get("relocation", {}).get("status") in ("offered", "moved"):
        return RelocationOutcome()  # one offer per case; the existing offer stands

    booking = PostgresBooking(db)
    stay_rec = await booking.stay(reservation_id)
    current = await booking.unit(stay_rec.unit_id)
    start, end = stay_rec.check_in, stay_rec.check_out
    snap = await booking.snapshot(start, end)
    offerable = frozenset(
        u.id
        for u in snap.units
        if u.id != current.facts.id
        and unit_state(
            u.id, start, end, reservations=snap.reservations, holds=snap.holds, jobs=snap.jobs
        ).offerable
    )
    hours = (datetime.combine(start, time.min, tzinfo=UTC) - now).total_seconds() / 3600
    stay = Stay(
        unit=current.facts,
        guests=stay_rec.guests,
        check_in=start,
        check_out=end,
        hours_to_arrival=hours,
        other_flat_same_guest=await booking.other_flat_same_guest(reservation_id),
    )
    choice = choose(stay, snap.units, offerable, tuple(playbook.relocation.candidate_order))
    reasons = guard_reasons(stay, choice)
    if reasons:
        return _person(
            ticket,
            reasons[0],
            "The flat needs to change for this guest, but the agent must not offer a move: "
            + "; ".join(REASON_TEXT.get(r, r) for r in reasons)
            + ".",
            "Decide the replacement and the guest message yourself.",
            tried="Checked replacements against the guard rules; no offer was made.",
        )
    assert choice is not None  # guard_reasons returns GUARD_NO_FIT for None
    reply = _offer_text(playbook, language, choice.unit.name, choice.downgrade)
    problem = reply_problem(reply, playbook)
    if problem is not None:
        return _person(
            ticket,
            "offer text broke a guest rule",
            f"The offer text was not sent: {problem}.",
            "Write the offer yourself.",
            tried="Generated the offer from the playbook text.",
        )

    availability = PostgresUnitAvailability(db)
    already_blocked = await db.scalar(
        sa.select(sa.func.count())
        .select_from(UnitHold)
        .where(UnitHold.unit_id == current.facts.id, UnitHold.status != HoldStatus.released)
    )
    defect = None
    if not already_blocked:  # a unit fix ticket may already block the flat; one hold is enough
        try:
            defect = await availability.place_hold(
                unit_id=current.facts.id,
                ticket_id=ticket.id,
                kind=HoldKind.defect,
                reason=f"Guest relocated out of {current.name}",
                placed_by=HoldPlacer.agent,
                now=now,
            )
        except HoldExists:
            defect = None
    replacement = await availability.place_hold(
        unit_id=choice.unit.id,
        ticket_id=ticket.id,
        kind=HoldKind.closure,
        reason=f"Replacement offered to a guest from {current.name}",
        placed_by=HoldPlacer.agent,
        now=now,
    )
    _set_relocation(
        ticket,
        status="offered",
        reservation_id=reservation_id,
        from_unit_id=current.facts.id,
        to_unit_id=choice.unit.id,
        replacement_hold_id=str(replacement.id),
        defect_hold_id=str(defect.id) if defect is not None else None,
        downgrade=choice.downgrade,
        rank=choice.category,
        require_person=_require_person(playbook, ticket.case_type or ""),
        offered_at=now.isoformat(),
    )
    db.add(
        TicketEventRow(
            ticket_id=ticket.id,
            at=now,
            actor=EventActor.agent,
            kind=TicketEventKind.relocation_offered,
            cause="Offered one replacement unit to the guest",
            data={
                "to_unit_id": choice.unit.id,
                "rank": choice.category,
                "downgrade": choice.downgrade,
            },
        )
    )
    await db.flush()
    return RelocationOutcome(reply_text=reply)


async def _execute(
    db: AsyncSession,
    ticket: Ticket,
    *,
    playbook: Playbook,
    reservation_id: str,
    language: str,
    decision: AgentDecision,
    store: PostgresTicketStore,
    notifier: Notifier | None,
    now: datetime,
) -> RelocationOutcome:
    rel = dict((ticket.state or {}).get("relocation") or {})
    if rel.get("require_person"):
        return _person(
            ticket,
            "playbook requires a specialist to confirm the move",
            "The guest accepted a relocation the playbook leaves to a specialist.",
            "Confirm the move and send the new check-in details.",
            tried="Offered one replacement and held it; no move made.",
        )
    book = PostgresBooking(db)
    stay_rec = await book.stay(reservation_id)
    to_unit = rel["to_unit_id"]
    hold_id = uuid.UUID(rel["replacement_hold_id"])
    reasons = execution_reasons_from(rel, decision.downgrade_accepted)
    if reasons:
        return _person(
            ticket,
            reasons[0],
            "The guest said yes but the downgrade was not explicitly accepted.",
            "Ask the guest to confirm the smaller flat explicitly.",
            tried="Offered one replacement with the downgrade stated.",
        )
    snap = await book.snapshot(
        stay_rec.check_in, stay_rec.check_out, exclude_hold_ids=frozenset({hold_id})
    )
    free = unit_state(
        to_unit,
        stay_rec.check_in,
        stay_rec.check_out,
        reservations=snap.reservations,
        holds=snap.holds,
        jobs=snap.jobs,
    ).offerable
    if not free:
        return _person(
            ticket,
            "replacement is no longer available",
            "The replacement flat was taken or blocked after the offer.",
            "Find another flat and offer it.",
            tried="Re-checked the replacement before moving.",
        )
    try:
        await book.move_reservation(
            reservation_id,
            to_unit,
            ticket_id=ticket.id,
            now=now,
            cause="Guest accepted the relocation offer",
        )
        await book.release_hold(
            hold_id,
            ticket_id=ticket.id,
            now=now,
            cause="Replacement hold released: guest moved in",
        )
    except BookingError as exc:
        return _person(
            ticket,
            f"move refused: {exc}",
            "The booking system refused the move.",
            "Move the guest manually.",
            tried="Attempted the move.",
        )
    _set_relocation(ticket, status="moved", moved_at=now.isoformat())

    old = await book.unit(rel["from_unit_id"])
    new = await book.unit(to_unit)
    intro = _text(playbook.relocation.checkin_intro, language)
    details = compact_unit_facts(
        unit_name=new.name,
        address=new.address,
        city=new.city,
        check_in=stay_rec.check_in,
        check_out=stay_rec.check_out,
        unit_raw=new.raw,
    )
    checkin = f"{intro}\n{details}"
    if reply_problem(checkin, playbook) is not None:
        checkin = intro

    await store.apply(
        _follow_up_tasks(ticket, old.name, new.name, now),
        now,
        actor=EventActor.agent,
        created_by=CreatedBy.agent,
    )
    await assign_tasks(db, [ticket.id], now=now)

    deliveries: list[PendingDelivery] = []
    if notifier is not None:
        users = await staff_recipients_for_ticket(db, ticket.id, include_managers=True)
        items = [
            NotificationIn(
                user_id=u.id,
                kind="relocation",
                title=f"Guest moved · {old.name} → {new.name}",
                body=f"{ticket.title}. Calendar and information tasks are open for Central Ops.",
                link=f"/tickets/{ticket.id}",
                ticket_id=ticket.id,
                conversation_id=None,
                email=True,
                recipient_email=u.email,
            )
            for u in users
        ]
        deliveries = await notifier.record(db, items, now=now)
    return RelocationOutcome(extra_texts=[checkin], deliveries=deliveries)


def execution_reasons_from(rel: dict[str, Any], downgrade_accepted: bool) -> list[str]:
    if rel.get("downgrade") and not downgrade_accepted:
        return [GUARD_DOWNGRADE]
    return []


def _require_person(playbook: Playbook, case_type: str) -> bool:
    case = playbook.case(case_type)
    return case is not None and case.relocation_autonomy == "require_person"


def _follow_up_tasks(ticket: Ticket, old_name: str, new_name: str, now: datetime) -> list[Command]:
    calendar = TaskSpec(
        team="central_ops",
        kind=TaskKind.calendar,
        title=f"Confirm cleaning and blocking: {old_name} and {new_name}",
        blocks_closure=True,
        priority=Priority.high,
    )
    info = TaskSpec(
        team="property_management",
        kind=TaskKind.info,
        title=f"Relocation done: moved from {old_name} to {new_name}",
        blocks_closure=False,
        priority=Priority.medium,
    )
    return [
        AddTask(ticket_id=ticket.id, spec=calendar, cause="Relocation: calendar follow-up"),
        AddTask(ticket_id=ticket.id, spec=info, cause="Relocation: information follow-up"),
    ]
