"""Replays one data-pack situation through the real intake path (plan B6, C.7).

Bootstrap runs the history of the reservation's conversation through `handle_guest_message`
(guest messages) and inserts the staff/automation messages as rows. Each situation event then
runs the scheduler tick at its time, followed by `ingest_event`. The clock is a SimulatedClock."""

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.clock import SimulatedClock
from app.adapters.db import chat_repo
from app.adapters.db.models import Conversation, Message, Notification, Ticket, TicketEventRow
from app.domain.enums import MessageRole, TicketEventKind
from app.domain.events import EventKind, NormalizedEvent
from app.domain.playbook import Playbook
from app.ports.classifier import Classifier
from app.ports.llm import LLM
from app.ports.notifier import Notifier
from app.realtime.hub import Hub
from app.runtime.scheduler import publish_result, tick
from app.use_cases.handle_guest_message import handle_guest_message
from app.use_cases.ingest_event import ingest_event

BERLIN = ZoneInfo("Europe/Berlin")
BE_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = BE_ROOT / "data" / "arbio"

# Situation kind -> event kind. `email` is resolved by ingest_event (owner_email for owners).
KIND_MAP: dict[str, EventKind] = {
    "guest_message": EventKind.guest_message,
    "email": EventKind.partner_update,
    "phone_call": EventKind.phone_call,
    "technician_note": EventKind.technician_note,
    "partner_update": EventKind.partner_update,
    "automation": EventKind.automation,
    "review": EventKind.review,
    "device_event": EventKind.device_event,
    "outside_world": EventKind.outside_world,
    "cleaning": EventKind.cleaning_event,
    "arrival": EventKind.booking_event,
    "checkout": EventKind.booking_event,
    "new_booking": EventKind.booking_event,
}


class UnknownSituation(LookupError):
    def __init__(self, sid: str, known: list[str]) -> None:
        super().__init__(f"unknown situation {sid!r}; valid ids: {', '.join(known)}")


@dataclass(frozen=True)
class SituationEvent:
    at: datetime
    kind: str
    by: str
    text: str
    reservation_id: str | None
    unit_id: str | None

    @property
    def conditional(self) -> bool:
        """A line that says what may still happen ("If someone calls ..."), not what happened."""
        return self.text.startswith("If")

    @property
    def hhmm(self) -> str:
        return self.at.astimezone(BERLIN).strftime("%H:%M")


@dataclass(frozen=True)
class Situation:
    id: str
    title: str
    unit_id: str
    reservation_id: str
    events: tuple[SituationEvent, ...]


def snapshot_at(data_dir: Path = DATA_DIR) -> datetime:
    meta = json.loads((data_dir / "_meta.json").read_text(encoding="utf-8"))
    return datetime.fromisoformat(meta["snapshotAt"]).astimezone(UTC)


def situation_ids(data_dir: Path = DATA_DIR) -> list[str]:
    return [s["id"] for s in json.loads((data_dir / "situations.json").read_text(encoding="utf-8"))]


def load_situation(sid: str, data_dir: Path = DATA_DIR) -> Situation:
    raw = json.loads((data_dir / "situations.json").read_text(encoding="utf-8"))
    match = next((s for s in raw if s["id"] == sid), None)
    if match is None:
        raise UnknownSituation(sid, [s["id"] for s in raw])
    refs = match.get("refs", {})
    reservation_id = refs["reservationResourceIds"][0]
    unit_id = refs["unitResourceIds"][0]
    events = tuple(
        sorted(
            (
                SituationEvent(
                    at=datetime.fromisoformat(e["at"]).astimezone(UTC),
                    kind=e["kind"],
                    by=e["by"],
                    text=e["text"],
                    reservation_id=(e.get("refs") or {}).get(
                        "reservationResourceId", reservation_id
                    ),
                    unit_id=unit_id,
                )
                for e in match["whatCanStillHappen"]
            ),
            key=lambda e: e.at,
        )
    )
    return Situation(
        id=match["id"],
        title=match["title"],
        unit_id=unit_id,
        reservation_id=reservation_id,
        events=events,
    )


def to_normalized(event: SituationEvent) -> NormalizedEvent:
    kind = KIND_MAP.get(event.kind)
    if kind is None:
        raise ValueError(f"no event mapping for situation kind {event.kind!r}")
    return NormalizedEvent(
        at=event.at,
        kind=kind,
        source=event.by,
        text=event.text,
        reservation_id=event.reservation_id,
        unit_id=event.unit_id,
    )


def parse_include(value: str | None) -> frozenset[str]:
    """`--include-conditional "11:40,12:10"` -> {"11:40", "12:10"}."""
    if not value:
        return frozenset()
    return frozenset(part.strip() for part in value.split(",") if part.strip())


@dataclass
class ReplayStep:
    event: SituationEvent | None
    lines: list[str] = field(default_factory=list)


class Replayer:
    """Drives one situation. Holds the cursor; the caller decides which conditional events fire."""

    def __init__(
        self,
        *,
        sessions: Callable[[], AsyncSession],
        clock: SimulatedClock,
        situation: Situation,
        playbook: Playbook,
        llm: LLM,
        classifier: Classifier,
        notifier: Notifier,
        hub: Hub,
    ) -> None:
        self.sessions = sessions
        self.clock = clock
        self.situation = situation
        self.playbook = playbook
        self.llm = llm
        self.classifier = classifier
        self.notifier = notifier
        self.hub = hub
        self.fired: set[int] = set()

    async def bootstrap(self, data_dir: Path = DATA_DIR) -> int | None:
        """Replays the history before the snapshot. Returns the number of history messages, or
        None when the reservation already has a conversation with messages."""
        async with self.sessions() as db:
            conversation = (
                await db.execute(
                    sa.select(Conversation).where(
                        Conversation.reservation_id == self.situation.reservation_id
                    )
                )
            ).scalar_one_or_none()
            if conversation is not None:
                count = (
                    await db.execute(
                        sa.select(sa.func.count())
                        .select_from(Message)
                        .where(Message.conversation_id == conversation.id)
                    )
                ).scalar_one()
                if count:
                    return None
        history = _history(self.situation.reservation_id, data_dir)
        snapshot = snapshot_at(data_dir)
        for item in history:
            if item["at"] >= snapshot:
                continue
            self.clock.set(item["at"])
            async with self.sessions() as db:
                if item["incoming"]:
                    await handle_guest_message(
                        db,
                        llm=self.llm,
                        playbook=self.playbook,
                        reservation_id=self.situation.reservation_id,
                        text=item["body"],
                        now=item["at"],
                    )
                else:
                    conversation = await chat_repo.ensure_conversation(
                        db, self.situation.reservation_id, "en", item["at"]
                    )
                    await chat_repo.add_message(
                        db,
                        conversation_id=conversation.id,
                        role=item["role"],
                        text=item["body"],
                        at=item["at"],
                        llm_meta={"kind": "history"},
                    )
                    await db.commit()
        self.clock.set(snapshot)
        return len(history)

    def skip(self, event: SituationEvent) -> None:
        """Marks an event as passed without firing it."""
        self.fired.add(self.situation.events.index(event))

    def next_event(self, include: frozenset[str] | bool = False) -> SituationEvent | None:
        """The next unfired event. Conditional ones pass only if `include` is True or lists their
        HH:MM."""
        for index, event in enumerate(self.situation.events):
            if index in self.fired or not self._allowed(event, include):
                continue
            return event
        return None

    def remaining(self, include: frozenset[str] | bool = False) -> int:
        return sum(
            1
            for index, event in enumerate(self.situation.events)
            if index not in self.fired and self._allowed(event, include)
        )

    @staticmethod
    def _allowed(event: SituationEvent, include: frozenset[str] | bool) -> bool:
        if not event.conditional:
            return True
        if isinstance(include, bool):
            return include
        return event.hhmm in include

    async def fire(self, event: SituationEvent) -> ReplayStep:
        """Scheduler tick at the event time, then the event itself. Returns the timeline lines."""
        self.fired.add(self.situation.events.index(event))
        marker = await self._last_seq()
        started = datetime.now(UTC)
        self.clock.set(event.at)
        async with self.sessions() as db:
            tick_result = await tick(
                db,
                playbook=self.playbook,
                llm=self.llm,
                notifier=self.notifier,
                now=event.at,
            )
            await db.commit()
        publish_result(self.hub, tick_result)
        if tick_result.deliveries:
            await self.notifier.deliver(tick_result.deliveries)
        async with self.sessions() as db:
            ingest = await ingest_event(
                db,
                to_normalized(event),
                clock=self.clock,
                playbook=self.playbook,
                llm=self.llm,
                classifier=self.classifier,
                notifier=self.notifier,
                hub=self.hub,
            )
        if ingest.deliveries:
            await self.notifier.deliver(ingest.deliveries)
        touched = set(ingest.ticket_ids) | set(tick_result.ticket_ids)
        lines = await self._timeline(event, touched, marker, started)
        return ReplayStep(event=event, lines=lines)

    async def finish(self, until: datetime) -> ReplayStep:
        """One more tick at `until` after the last event."""
        marker = await self._last_seq()
        started = datetime.now(UTC)
        self.clock.set(until)
        async with self.sessions() as db:
            tick_result = await tick(
                db,
                playbook=self.playbook,
                llm=self.llm,
                notifier=self.notifier,
                now=until,
            )
            await db.commit()
        publish_result(self.hub, tick_result)
        if tick_result.deliveries:
            await self.notifier.deliver(tick_result.deliveries)
        lines = await self._timeline(None, set(tick_result.ticket_ids), marker, started, until)
        return ReplayStep(event=None, lines=lines)

    async def _last_seq(self) -> int:
        async with self.sessions() as db:
            return (
                await db.execute(sa.select(sa.func.coalesce(sa.func.max(TicketEventRow.seq), 0)))
            ).scalar_one()

    async def _timeline(
        self,
        event: SituationEvent | None,
        touched: set[uuid.UUID],
        marker: int,
        started: datetime,
        at: datetime | None = None,
    ) -> list[str]:
        async with self.sessions() as db:
            tickets = {
                t.id: t
                for t in (
                    await db.execute(sa.select(Ticket).where(Ticket.id.in_(touched)))
                ).scalars()
            }
            events = (
                (
                    await db.execute(
                        sa.select(TicketEventRow)
                        .where(
                            TicketEventRow.seq > marker,
                            TicketEventRow.ticket_id.in_(touched) if touched else sa.false(),
                        )
                        .order_by(TicketEventRow.seq)
                    )
                )
                .scalars()
                .all()
            )
            notes = (
                (
                    await db.execute(
                        sa.select(Notification).where(
                            Notification.created_at >= started,
                            Notification.ticket_id.in_(touched) if touched else sa.false(),
                        )
                    )
                )
                .scalars()
                .all()
            )
        when = (event.at if event else at or self.clock.now()).astimezone(BERLIN).strftime("%H:%M")
        head = f"{when} {event.kind} {event.by}" if event else f"{when} tick"
        ticket_labels = ", ".join(f"ARB-{t.number}" for t in tickets.values()) or "-"
        parts: list[str] = []
        for row in events:
            label = _event_label(row)
            if label:
                parts.append(label)
        for note in notes:
            parts.append(f"notify: {note.title}")
        body = "; ".join(parts) if parts else "no change"
        return [f"{head} → case {ticket_labels}: {body}"]


def _event_label(row: TicketEventRow) -> str | None:
    if row.kind in (TicketEventKind.triage, TicketEventKind.note):
        return None
    if row.kind is TicketEventKind.check_flag:
        return f"flag {(row.data or {}).get('code')}"
    if row.kind is TicketEventKind.hold_escalated:
        return f"hold escalated step {(row.data or {}).get('step')}"
    if row.kind is TicketEventKind.chased:
        return f"chase {row.cause}"
    return f"{row.kind.value}: {row.cause}" if row.cause else row.kind.value


def _history(reservation_id: str, data_dir: Path) -> list[dict]:
    """Conversation history of one reservation, oldest first, with roles mapped."""
    raw = json.loads((data_dir / "conversations.json").read_text(encoding="utf-8"))
    conversation = next((c for c in raw if c.get("reservationResourceId") == reservation_id), None)
    if conversation is None:
        return []
    items = []
    for message in conversation["messages"]:
        incoming = bool(message["isIncoming"])
        automated = bool(message.get("isAutomation")) or message.get("sentBy") == (
            "Arbio (automatic message)"
        )
        items.append(
            {
                "at": datetime.fromisoformat(message["date"]).astimezone(UTC),
                "body": message["body"],
                "incoming": incoming,
                "role": MessageRole.agent if automated else MessageRole.human,
            }
        )
    return sorted(items, key=lambda i: i["at"])
