"""Live copilot: private widgets that steer the specialist who owns a conversation.

It runs for every human-owned conversation, chat or voice, whether or not a call exists. The model
only proposes. Widget actions come from the server allowlist (`WidgetAction`), and nothing here
reaches the guest: widgets go to the staff topic only.

The widget set is a live view: each run replaces the previous set, and nothing is kept as history.
What the specialist did with a widget is the only thing that stays, as a ticket event
(`record_applied` / `applied_for`), so a reload still shows it.

`on_utterance` is called after each new message in the conversation. It is debounced per
conversation: a newer trigger cancels the pending or in-flight run, so the model never works on a
stale turn. Each conversation may run the model at most `MAX_RUNS_PER_MINUTE` times per minute.
"""

import asyncio
import logging
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

import sqlalchemy as sa
from fastapi import FastAPI
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db import chat_repo
from app.adapters.db.models import (
    Call,
    Conversation,
    Guest,
    Reservation,
    Ticket,
    TicketEventRow,
    Unit,
    User,
)
from app.agent.unit_facts import compact_unit_facts
from app.db import SessionLocal
from app.domain.auth import StaffMe
from app.domain.calls import AppliedAction, Widget, WidgetAction
from app.domain.enums import (
    CLOSED_STATUSES,
    CallState,
    ConversationOwner,
    EventActor,
    MessageRole,
    TicketEventKind,
)
from app.domain.playbook import Playbook
from app.realtime.topics import staff_conversation_topic
from app.runtime.tasks import spawn

log = logging.getLogger(__name__)

DEBOUNCE_S = 0.4
MAX_RUNS_PER_MINUTE = 20
MAX_WIDGETS = 3
CONTEXT_MESSAGES = 8
SHOWN_APPLIED = 10
MODEL_TIMEOUT_S = 10
TEAMS = frozenset(
    {
        "guest_comms",
        "guest_experience",
        "central_ops",
        "property_management",
        "maintenance",
        "cleaning",
    }
)

SYSTEM = (
    "You are a silent copilot for a hotel staff specialist who is talking to a guest, in a chat or "
    "on a live voice call. You never speak to the guest. Answer fast and keep every field short. "
    "Propose at most three widgets, most useful first, each tied to the guest's latest message:\n"
    "- say_this: one short sentence the specialist could say or send next, in the conversation "
    "language.\n"
    "- fact: a fact from the case, the stay or the unit the specialist needs right now.\n"
    "- heads_up: a risk to avoid, such as an open case, a deadline or a frustrated guest.\n"
    "- action: a one-click step. Use ping_team (notify a team) or create_task (a task for a team "
    "with a title), and only when clearly useful. Teams: " + ", ".join(sorted(TEAMS)) + ".\n"
    "Fields: title up to 6 words, body up to 25 words, reason up to 10 words (why now), source up "
    "to 5 words (where it comes from). Keep a current widget as it is when it still applies; drop "
    "what the latest message made stale. Never repeat anything the specialist already "
    "handled. Return no widgets when nothing helps."
)


class ModelWidget(BaseModel):
    """The model's proposal. The server assigns ids and drops actions it cannot allow."""

    kind: Literal["say_this", "fact", "heads_up", "action"]
    title: str
    body: str
    reason: str
    source: str
    action: WidgetAction | None = None


class CopilotOutput(BaseModel):
    widgets: list[ModelWidget]


@dataclass
class _Lane:
    """Per-conversation state: the pending run, the run times and the visible widget set."""

    pending: asyncio.Task[None] | None = None
    runs: deque[float] = field(default_factory=deque)
    widgets: list[Widget] = field(default_factory=list)
    closed: deque[str] = field(
        default_factory=lambda: deque(maxlen=12)
    )  # titles acted on or dismissed


def _lane(app: FastAPI, conversation_id: uuid.UUID | str) -> _Lane:
    if not hasattr(app.state, "copilot_lanes"):
        app.state.copilot_lanes = {}
    lanes: dict[str, _Lane] = app.state.copilot_lanes
    return lanes.setdefault(str(conversation_id), _Lane())


def current_widgets(app: FastAPI, conversation_id: uuid.UUID | str) -> list[Widget]:
    """The visible widget set of a conversation, as last published."""
    return list(_lane(app, conversation_id).widgets)


def publish(app: FastAPI, conversation_id: uuid.UUID, call_id: uuid.UUID | None) -> None:
    """Sends the current set to staff watchers; the set replaces whatever they showed."""
    app.state.hub.publish(
        staff_conversation_topic(conversation_id),
        {
            "type": "copilot",
            "conversation_id": str(conversation_id),
            "call_id": str(call_id) if call_id is not None else None,
            "widgets": [w.model_dump(mode="json") for w in current_widgets(app, conversation_id)],
        },
    )


def on_utterance(app: FastAPI, conversation_id: uuid.UUID) -> None:
    """Schedules a copilot run for the conversation. Sync and DB-free: the run reads the DB."""
    lane = _lane(app, conversation_id)
    if lane.pending is not None:
        lane.pending.cancel()  # also cancels a model call still in flight
    lane.pending = spawn(_run(app, conversation_id, lane), name=f"copilot:{conversation_id}")


def clear(app: FastAPI, conversation_id: uuid.UUID, call_id: uuid.UUID | None = None) -> None:
    """Drops the widgets and any pending run, e.g. when the conversation goes back to the agent."""
    lane = _lane(app, conversation_id)
    if lane.pending is not None:
        lane.pending.cancel()
        lane.pending = None
    lane.closed.clear()
    if lane.widgets:
        lane.widgets = []
        publish(app, conversation_id, call_id)


def remove_widget(app: FastAPI, conversation_id: uuid.UUID, widget_id: str) -> Widget | None:
    """Takes a widget out of the visible set; its title is kept so it is not proposed again."""
    lane = _lane(app, conversation_id)
    widget = next((w for w in lane.widgets if w.id == widget_id), None)
    if widget is None:
        return None
    lane.widgets = [w for w in lane.widgets if w.id != widget_id]
    lane.closed.append(widget.title)
    return widget


async def live_human_call(db: AsyncSession, conversation_id: uuid.UUID) -> Call | None:
    """The call on this conversation while a specialist is on it."""
    return (
        await db.execute(
            sa.select(Call)
            .where(Call.conversation_id == conversation_id, Call.state == CallState.human)
            .limit(1)
        )
    ).scalar_one_or_none()


def is_human_owned(conversation: Conversation) -> bool:
    return conversation.owner == ConversationOwner.human and conversation.owner_user_id is not None


def action_allowed(action: WidgetAction) -> bool:
    if action.team not in TEAMS:
        return False
    return action.id != "create_task" or bool(action.title)


def _to_widget(item: ModelWidget, current: list[Widget]) -> Widget:
    """A kept widget (same kind and title) keeps its id, so the console does not redraw it."""
    action = item.action if item.action is not None and action_allowed(item.action) else None
    same = next((w for w in current if (w.kind, w.title) == (item.kind, item.title)), None)
    return Widget(
        id=same.id if same is not None else str(uuid.uuid4()),
        kind=item.kind,
        title=item.title,
        body=item.body,
        reason=item.reason,
        source=item.source,
        action=action,
    )


def _rate_limited(lane: _Lane) -> bool:
    now = time.monotonic()
    while lane.runs and now - lane.runs[0] > 60:
        lane.runs.popleft()
    if len(lane.runs) >= MAX_RUNS_PER_MINUTE:
        return True
    lane.runs.append(now)
    return False


def _role(role: MessageRole) -> str:
    if role == MessageRole.guest:
        return "Guest"
    return "Specialist" if role == MessageRole.human else "Agent"


async def _context_prompt(db: AsyncSession, conversation: Conversation, playbook: Playbook) -> str:
    row = (
        await db.execute(
            sa.select(Reservation, Guest.name, Unit)
            .join(Guest, Reservation.guest_id == Guest.id)
            .join(Unit, Reservation.unit_id == Unit.id)
            .where(Reservation.id == conversation.reservation_id)
        )
    ).first()
    reservation, guest_name, unit = row if row else (None, None, None)
    tickets = list(
        (
            await db.execute(
                sa.select(Ticket)
                .where(Ticket.conversation_id == conversation.id)
                .where(Ticket.status.notin_(list(CLOSED_STATUSES)))
                .order_by(Ticket.number)
            )
        )
        .scalars()
        .all()
    )
    lines: list[str] = [f"Conversation language: {conversation.language}"]
    if reservation is not None and unit is not None:
        lines.append(
            compact_unit_facts(
                unit_name=unit.name,
                address=unit.address,
                city=unit.city,
                check_in=reservation.check_in,
                check_out=reservation.check_out,
                unit_raw=unit.raw,
            )
        )
    lines.append(f"Guest name: {guest_name or 'unknown'}")
    if tickets:
        lines.append("Open cases:")
        for ticket in tickets:
            lines.append(
                f"- ARB-{ticket.number} [{ticket.priority.value}] {ticket.title} "
                f"(status {ticket.status.value})"
            )
            case_type = playbook.case(ticket.case_type) if ticket.case_type else None
            if case_type is not None and case_type.steps:
                lines.append("  Playbook steps: " + "; ".join(case_type.steps))
    messages = await chat_repo.recent_messages(db, conversation.id, limit=CONTEXT_MESSAGES)
    lines.append("Latest messages, newest last:")
    lines.extend(f"{_role(m.role)}: {m.text}" for m in messages)
    return "\n".join(lines)


async def applied_for(db: AsyncSession, ticket_id: uuid.UUID) -> list[AppliedAction]:
    """What the specialists did from copilot widgets on this ticket, newest first.

    Ordered by the event's insert order (`seq`), not `at`: a frozen clock gives equal times.
    """
    rows = (
        await db.execute(
            sa.select(TicketEventRow, User.name)
            .outerjoin(User, User.id == TicketEventRow.actor_user_id)
            .where(
                TicketEventRow.ticket_id == ticket_id,
                TicketEventRow.kind == TicketEventKind.note,
                TicketEventRow.data.has_key("copilot"),
            )
            .order_by(TicketEventRow.seq.desc())
            .limit(SHOWN_APPLIED)
        )
    ).all()
    return [
        AppliedAction(
            id=event.data["copilot"]["widget_id"],
            label=event.data["copilot"]["label"],
            outcome=event.data["copilot"]["outcome"],
            result=event.data["copilot"].get("result"),
            at=event.at,
            by_name=name,
        )
        for event, name in rows
    ]


def record_applied(
    db: AsyncSession,
    ticket_id: uuid.UUID,
    me: StaffMe,
    now: datetime,
    widget: Widget,
    outcome: Literal["said", "sent", "applied"],
    *,
    label: str,
    result: str | None,
) -> None:
    verb = {"said": "Said", "sent": "Sent", "applied": "Applied"}[outcome]
    data: dict[str, object] = {"widget_id": widget.id, "label": label, "outcome": outcome}
    if result is not None:
        data["result"] = result
    db.add(
        TicketEventRow(
            ticket_id=ticket_id,
            at=now,
            actor=EventActor.human,
            actor_user_id=me.id,
            kind=TicketEventKind.note,
            cause=f"{verb} from copilot: {widget.title}",
            data={"copilot": data},
        )
    )


async def _run(app: FastAPI, conversation_id: uuid.UUID, lane: _Lane) -> None:
    await asyncio.sleep(DEBOUNCE_S)
    async with SessionLocal() as db:
        conversation = await db.get(Conversation, conversation_id)
        if conversation is None or not is_human_owned(conversation):
            return
        owner_id = conversation.owner_user_id
        call = await live_human_call(db, conversation_id)
        call_id = call.id if call is not None else None
        prompt = await _context_prompt(db, conversation, app.state.playbook.get())
        prompt += (
            f"\nChannel: live voice call (reason: {call.reason or 'unknown'}), speak short "
            "sentences."
            if call is not None
            else "\nChannel: written chat."
        )
    if lane.closed:
        prompt += "\nAlready handled by the specialist, do not repeat: " + "; ".join(lane.closed)
    if lane.widgets:
        prompt += "\nCurrent widgets: " + "; ".join(f"{w.kind}: {w.title}" for w in lane.widgets)
    if _rate_limited(lane):
        log.info("copilot rate limit reached for conversation %s", conversation_id)
        return

    try:
        result = await app.state.llm.generate_json(
            tier="lite",
            system=SYSTEM,
            prompt=prompt,
            schema=CopilotOutput,
            timeout_s=MODEL_TIMEOUT_S,
        )
    except Exception:  # the specialist simply keeps the widgets already shown
        log.warning("copilot failed for conversation %s", conversation_id, exc_info=True)
        return

    async with SessionLocal() as db:
        conversation = await db.get(Conversation, conversation_id)
        if conversation is None or conversation.owner_user_id != owner_id:
            return  # handed back or taken by someone else while the model ran
        if not is_human_owned(conversation):
            return
    proposed = [item for item in result.value.widgets if item.title not in lane.closed]
    lane.widgets = [_to_widget(item, lane.widgets) for item in proposed[:MAX_WIDGETS]]
    publish(app, conversation_id, call_id)
