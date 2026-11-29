import uuid
from dataclasses import dataclass, field
from datetime import datetime

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import Person, TicketEventRow
from app.adapters.db.ticket_store import PostgresTicketStore
from app.domain.enums import EventActor, TaskStatus, TicketEventKind
from app.domain.events import PARTNER_KINDS, Analysis, EventKind, NormalizedEvent
from app.domain.playbook import Playbook
from app.domain.reconcile import AddTask, CreateCase, Flag, UpdateCase, reconcile
from app.domain.tasks import Case
from app.ports.classifier import ChoiceQ, Classifier, NoulQ, Q, ScoreQ
from app.ports.clock import Clock
from app.ports.llm import LLM, LLMError
from app.ports.notifier import NotificationIn, Notifier, PendingDelivery
from app.ports.tickets import ApplyResult
from app.realtime.hub import Hub
from app.use_cases.assign import assign_tasks
from app.use_cases.field import assignment_items
from app.use_cases.guest_owner import assign_guest_owners, staff_recipients_for_ticket
from app.use_cases.handle_guest_message import _lock_turn, handle_guest_message
from app.use_cases.holds import place_holds_for_case

# Triage options. `other` maps to noise. Criteria are short paraphrases of the playbook.
TRIAGE_OPTIONS: dict[str, str] = {
    "noise": "Small talk, thanks, or nothing that changes the work.",
    "status_update": "Progress on the job without a result yet (on the way, parts ordered).",
    "resolution_signal": "The message says the problem is fixed or the job is done.",
    "new_issue": "A new problem that is not yet tracked.",
    "needs_human": "Unclear, sensitive, or a decision only a person should make.",
    "emergency": "A medical or life-threatening emergency, or a gas, fire or flood risk.",
    "other": "Anything not covered by the other options.",
}
CATEGORY_CONFIDENCE_FLOOR = 0.7
URGENCY_LEVELS = ["low", "medium", "high", "urgent"]
TEAM_BY_PERSON_KIND: dict[str, str] = {
    "Technician": "maintenance",
    "Cleaner": "cleaning",
    "Owner": "property_management",
}


class PartnerNote(BaseModel):
    task_status: TaskStatus | None = None
    waiting_on: str | None = None
    due_at: datetime | None = None
    summary: str = ""


PARTNER_SYSTEM = (
    "Extract what a partner's message says about a maintenance or cleaning task. "
    "Return JSON only. task_status is one of todo, in_progress, waiting, done, or null if "
    "unclear. Never invent times: due_at only if the message states a date and time. "
    "summary is one short English sentence without guest names."
)


@dataclass
class _Call:
    """One model call; written as a `triage` event on every ticket the event touched."""

    model: str
    latency_ms: int
    input_tokens: int
    fallback: bool
    error: str | None = None
    output_tokens: int = 0
    cost_usd: float | None = None


@dataclass
class IngestResult:
    ticket_ids: list[uuid.UUID]
    flags: list[Flag]
    deliveries: list[PendingDelivery] = field(default_factory=list)


async def _resolve_sender(db: AsyncSession, source: str) -> Person | None:
    """Matches a sender label to a people row by email (if it has one) or by exact name."""
    label = source.strip().lower()
    if not label:
        return None
    if "@" in label:
        cond = sa.func.lower(Person.email) == label
    else:
        cond = sa.func.lower(Person.name) == label
    return (await db.execute(sa.select(Person).where(cond).limit(1))).scalars().first()


def _category(value: str, confidence: float) -> str:
    if value == "emergency":
        return "emergency"
    if value == "other":
        value = "noise"
    if confidence < CATEGORY_CONFIDENCE_FLOOR:
        return "needs_human"
    return value


def _usage(calls: list[_Call]) -> dict[str, object]:
    """Totals of one ingest's model calls, stored as the data of its triage row."""
    costs = [c.cost_usd for c in calls if c.cost_usd is not None]
    errors = [c.error for c in calls if c.error]
    return {
        "model": ", ".join(dict.fromkeys(c.model for c in calls if c.model)),
        "calls": len(calls),
        "latency_ms": sum(c.latency_ms for c in calls),
        "input_tokens": sum(c.input_tokens for c in calls),
        "output_tokens": sum(c.output_tokens for c in calls),
        "cost_usd": round(sum(costs), 10) if costs else None,
        "fallback": any(c.fallback for c in calls),
        "error": errors[0] if errors else None,
    }


async def _partner_analysis(
    *,
    text: str,
    candidates: list[Case],
    classifier: Classifier,
    llm: LLM,
    source: str,
) -> tuple[Analysis, list[_Call]]:
    calls: list[_Call] = []
    questions: dict[str, Q] = {
        "category": ChoiceQ(
            instructions="Which option best describes this message about the job?",
            options=TRIAGE_OPTIONS,
        ),
        "resolved": NoulQ(instructions="Does the message say the problem is fixed?"),
        "urgency": ScoreQ(instructions="How urgent is the message?", levels=URGENCY_LEVELS),
    }
    if len(candidates) >= 2:
        options = {f"ARB-{c.number}": c.title for c in candidates}
        options["none"] = "None of these cases"
        questions["ticket"] = ChoiceQ(
            instructions="Which open case does this message concern?", options=options
        )

    category = "needs_human"
    resolved = False
    ticket_number: int | None = None
    try:
        cls = await classifier.classify(text, questions)
        calls.append(
            _Call(
                model=cls.model,
                latency_ms=cls.latency_ms,
                input_tokens=cls.input_tokens,
                output_tokens=cls.output_tokens,
                cost_usd=cls.cost_usd,
                fallback=cls.fallback,
            )
        )
        cat_answer = cls.answers["category"]
        category = _category(str(cat_answer.value), cat_answer.confidence)
        if "resolved" in cls.answers:
            resolved = bool(cls.answers["resolved"].value)
        if "ticket" in cls.answers:
            value = str(cls.answers["ticket"].value)
            if value.startswith("ARB-") and value[4:].isdigit():
                ticket_number = int(value[4:])
    except Exception as exc:  # noqa: BLE001 - a failed triage becomes "a person decides"
        calls.append(
            _Call(model="", latency_ms=0, input_tokens=0, fallback=False, error=str(exc)[:200])
        )

    note = PartnerNote()
    try:
        result = await llm.generate_json(
            tier="lite",
            system=PARTNER_SYSTEM,
            prompt=f"Message from {source}:\n{text}",
            schema=PartnerNote,
            timeout_s=3.0,
        )
        note = result.value
        calls.append(
            _Call(
                model=result.model,
                latency_ms=result.latency_ms,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                cost_usd=result.cost_usd,
                fallback=False,
            )
        )
    except LLMError as exc:
        calls.append(
            _Call(model="", latency_ms=0, input_tokens=0, fallback=False, error=str(exc)[:200])
        )

    analysis = Analysis(
        category=category,  # type: ignore[arg-type]
        ticket_number=ticket_number,
        resolved=resolved,
        summary=note.summary or text[:200],
        task_status=note.task_status,
        waiting_on=note.waiting_on,
        due_at=note.due_at,
    )
    return analysis, calls


def _owner_only(commands: list) -> list:
    """Owner mail may only create or add property_management work, never other teams'."""
    kept: list = []
    for command in commands:
        if isinstance(command, CreateCase):
            if command.team != "property_management":
                continue
            if any(t.team != "property_management" for t in command.tasks):
                continue
        if isinstance(command, AddTask) and command.spec.team != "property_management":
            continue
        kept.append(command)
    return kept


def _actor(event: NormalizedEvent) -> EventActor:
    if event.actor_team in ("maintenance", "cleaning"):
        return EventActor.field
    return EventActor.system


async def _notify_staff(
    db: AsyncSession,
    *,
    notifier: Notifier,
    created: list[uuid.UUID],
    flags: list[Flag],
    now: datetime,
) -> list[PendingDelivery]:
    """The guest owner of each ticket hears about its new cases and flags."""
    if not created and not flags:
        return []
    store = PostgresTicketStore(db)
    items: list[NotificationIn] = []
    for ticket_id in created:
        case = await store.get_case(ticket_id)
        if case is None:
            continue
        for user in await staff_recipients_for_ticket(db, ticket_id, include_managers=False):
            items.append(
                NotificationIn(
                    user_id=user.id,
                    kind="case_created",
                    title=f"New case ARB-{case.number}",
                    body=case.title,
                    ticket_id=ticket_id,
                )
            )
    for flag in flags:
        for user in await staff_recipients_for_ticket(db, flag.ticket_id, include_managers=False):
            items.append(
                NotificationIn(
                    user_id=user.id,
                    kind="flag",
                    title=f"Check needed: {flag.code}",
                    body=flag.message,
                    ticket_id=flag.ticket_id,
                )
            )
    return await notifier.record(db, items, now=now)


async def ingest_event(
    db: AsyncSession,
    event: NormalizedEvent,
    *,
    clock: Clock,
    playbook: Playbook,
    llm: LLM,
    classifier: Classifier,
    notifier: Notifier,
    hub: Hub | None = None,
) -> IngestResult:
    """Applies one event to the case board and commits it.

    Guest messages delegate to `handle_guest_message`, which commits itself. Owner senders
    never write `messages`; their events only reach property_management tasks."""
    now = clock.now()

    if event.kind is EventKind.guest_message:
        if event.reservation_id is None:
            raise ValueError("guest_message needs a reservation_id")
        turn = await handle_guest_message(
            db,
            llm=llm,
            playbook=playbook,
            reservation_id=event.reservation_id,
            text=event.text,
            now=now,
            notifier=notifier,
        )
        return IngestResult(ticket_ids=turn.ticket_ids, flags=[], deliveries=turn.deliveries)

    person = await _resolve_sender(db, event.source)
    if person is not None:
        updates: dict[str, object] = {}
        if event.actor_ref is None:
            updates["actor_ref"] = person.id
        if event.actor_team is None and person.kind in TEAM_BY_PERSON_KIND:
            updates["actor_team"] = TEAM_BY_PERSON_KIND[person.kind]
        if person.kind == "Owner" and event.kind is EventKind.partner_update:
            updates["kind"] = EventKind.owner_email
        if updates:
            event = event.model_copy(update=updates)

    if event.reservation_id:
        await _lock_turn(db, event.reservation_id, event.unit_id)

    store = PostgresTicketStore(db)
    # Includes the unit fix ticket: a technician's note or the owner's email belongs on it.
    candidates = await store.open_cases(reservation_id=event.reservation_id, unit_id=event.unit_id)
    commands: list = []
    calls: list[_Call] = []

    if event.kind is EventKind.booking_event:
        # Booking changes do not write cases here; arrival and checkout checks run in the tick.
        pass
    elif event.kind is EventKind.outside_world:
        targets = candidates
        if event.unit_id is None and event.reservation_id is None:
            targets = [c for c in await store.list_cases() if c.is_open]
        commands = [
            UpdateCase(
                ticket_id=c.id, note=event.text[:200], cause=f"Outside world: {event.source}"
            )
            for c in targets
        ]
    elif event.kind in (EventKind.review, EventKind.automation):
        commands = [
            UpdateCase(ticket_id=c.id, note=event.text[:200], cause=f"{event.kind}: {event.source}")
            for c in candidates
        ]
    elif event.kind is EventKind.cleaning_event:
        commands = [
            UpdateCase(ticket_id=c.id, note=event.text[:200], cause=f"Cleaning: {event.source}")
            for c in candidates
        ]
    elif event.kind is EventKind.device_event:
        if playbook.case("lockout_access") is None:
            raise ValueError("playbook has no lockout_access case type")
        analysis = Analysis(
            category="new_issue",
            case_type_id="lockout_access",
            summary=event.text[:200],
        )
        commands = reconcile(event, analysis, candidates, playbook, now)
    elif event.kind in PARTNER_KINDS:
        analysis, calls = await _partner_analysis(
            text=event.text,
            candidates=candidates,
            classifier=classifier,
            llm=llm,
            source=event.source,
        )
        commands = reconcile(event, analysis, candidates, playbook, now)
    else:
        raise ValueError(f"unsupported event kind for ingest: {event.kind}")

    if event.kind is EventKind.owner_email:
        commands = _owner_only(commands)
    applied = ApplyResult()
    if commands:
        applied = await store.apply(commands, now, actor=_actor(event))

    created = list(applied.created)
    owner_items = await assign_guest_owners(db, created, now=now)
    hold_flags: list[Flag] = []
    fix_items: list[NotificationIn] = []
    fix_ticket_ids: list[uuid.UUID] = []
    for ticket_id in created:
        case = await store.get_case(ticket_id)
        if case is not None:
            hold_outcome = await place_holds_for_case(db, case, playbook, now)
            hold_flags.extend(hold_outcome.flags)
            fix_items.extend(hold_outcome.notifications)
            fix_ticket_ids.extend(hold_outcome.fix_ticket_ids)
    if hold_flags:
        await store.apply(list(hold_flags), now)
    flags = [*applied.flags, *hold_flags]

    ticket_ids = sorted(set(applied.touched) | set(created), key=str)
    assigned = await assign_tasks(db, [*ticket_ids, *fix_ticket_ids], now=now)

    if calls:
        # One triage row per touched ticket per ingest: the classifier and the note call together.
        usage = _usage(calls)
        for ticket_id in ticket_ids:
            db.add(
                TicketEventRow(
                    id=uuid.uuid4(),
                    ticket_id=ticket_id,
                    at=now,
                    actor=EventActor.agent,
                    kind=TicketEventKind.triage,
                    cause=f"Triage: {event.kind}",
                    data=usage,
                )
            )

    deliveries = await _notify_staff(db, notifier=notifier, created=created, flags=flags, now=now)
    deliveries += await notifier.record(
        db, [*owner_items, *fix_items, *await assignment_items(db, assigned, now=now)], now=now
    )
    await db.commit()
    if hub is not None:
        for ticket_id in ticket_ids:
            hub.publish("board", {"type": "ticket", "ticket_id": str(ticket_id)})
        for ticket_id in fix_ticket_ids:
            hub.publish("board", {"type": "ticket", "ticket_id": str(ticket_id)})
    return IngestResult(ticket_ids=ticket_ids, flags=flags, deliveries=deliveries)
