"""Post-call summary: what happened, what is still open, and which teams need to act.

`on_call_ended` is called from the routes after commit (staff end and guest end). It is sync and
idempotent: each call is summarised once, and a second trigger while a run is in flight does
nothing. The run reads the transcript, asks the model, then stores the result as a private note
and ticket event, notifies the proposed teams, and opens a task where a call-back is needed.
"""

import logging
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from fastapi import FastAPI
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db import chat_repo
from app.adapters.db.models import Call, Message, TaskRow, Ticket, TicketEventRow, User
from app.adapters.db.ticket_store import PostgresTicketStore
from app.db import SessionLocal
from app.domain.calls import CallTranscriptLine, FollowUp
from app.domain.enums import CreatedBy, EventActor, MessageRole, TaskKind, TicketEventKind
from app.domain.reconcile import AddTask
from app.domain.tasks import TaskSpec
from app.ports.notifier import NotificationIn, PendingDelivery
from app.realtime.topics import staff_conversation_topic
from app.runtime.tasks import spawn
from app.use_cases.copilot import TEAMS

log = logging.getLogger(__name__)

SPOKEN_ROLES = (MessageRole.guest, MessageRole.agent, MessageRole.human)
MAX_FOLLOW_UPS = 5

SYSTEM = (
    "You summarise a finished hotel guest call for the staff who handle the case. "
    "Write a short summary of what the guest needed and what was done. State the outcome in one "
    "line. List follow-up teams only when work remains: team (one of: "
    + ", ".join(sorted(TEAMS))
    + "), reason, and needs_call (true when the guest must be called back)."
)


class ModelFollowUp(BaseModel):
    team: str
    reason: str
    needs_call: bool


class SummaryOutput(BaseModel):
    summary: str
    outcome: str
    follow_ups: list[ModelFollowUp]


def _in_flight(app: FastAPI) -> set[uuid.UUID]:
    if not hasattr(app.state, "call_summaries_in_flight"):
        app.state.call_summaries_in_flight = set()
    pending: set[uuid.UUID] = app.state.call_summaries_in_flight
    return pending


def on_call_ended(app: FastAPI, call_id: uuid.UUID) -> None:
    """Starts the summary for an ended call in the background. Idempotent."""
    pending = _in_flight(app)
    if call_id in pending:
        return
    pending.add(call_id)
    spawn(_run(app, call_id), name=f"call-summary:{call_id}")


async def transcript_messages(db: AsyncSession, call: Call) -> list[Message]:
    """The spoken messages the call covers, in order.

    The bounds are message seq marks taken at call start and end. Timestamps are not compared:
    call times come from the database clock while message times may come from a simulated app
    clock. A call without marks, from before they existed, takes the whole conversation.
    """
    if call.ended_at is None:
        return []
    query = sa.select(Message).where(
        Message.conversation_id == call.conversation_id,
        Message.role.in_(SPOKEN_ROLES),
    )
    if call.first_seq is not None:
        query = query.where(Message.seq > call.first_seq)
    if call.last_seq is not None:
        query = query.where(Message.seq <= call.last_seq)
    rows = await db.execute(query.order_by(Message.at, Message.seq))
    return list(rows.scalars())


async def transcript_lines(db: AsyncSession, call: Call) -> list[CallTranscriptLine]:
    messages = await transcript_messages(db, call)
    by_ids: set[uuid.UUID] = set()
    for m in messages:
        by = (m.llm_meta or {}).get("by")
        if by is not None:
            by_ids.add(uuid.UUID(by))
    names: dict[uuid.UUID, str] = {}
    if by_ids:
        rows = await db.execute(sa.select(User.id, User.name).where(User.id.in_(by_ids)))
        names = {user_id: name for user_id, name in rows.all()}
    lines: list[CallTranscriptLine] = []
    for m in messages:
        by = (m.llm_meta or {}).get("by")
        lines.append(
            CallTranscriptLine(
                role=m.role.value,
                text=m.text,
                at=m.at,
                by_name=names.get(uuid.UUID(by)) if by is not None else None,
            )
        )
    return lines


def _fallback(messages: Sequence[Message]) -> SummaryOutput:
    """Used when the model fails: counts plus the first and last guest line, no follow-ups."""
    guest_lines = [m.text for m in messages if m.role == MessageRole.guest]
    parts = [f"{len(messages)} messages on the call."]
    if guest_lines:
        parts.append(f"The guest first said: {guest_lines[0]}")
        if len(guest_lines) > 1:
            parts.append(f"Last from the guest: {guest_lines[-1]}")
    return SummaryOutput(
        summary=" ".join(parts),
        outcome="Automatic summary unavailable; review the transcript.",
        follow_ups=[],
    )


def _prompt(reason: str | None, messages: Sequence[Message]) -> str:
    lines = "\n".join(f"{m.role.value}: {m.text}" for m in messages)
    return f"Call reason: {reason or 'unknown'}\nTranscript:\n{lines}"


async def _newest_task_id(db: AsyncSession, ticket_id: uuid.UUID) -> str:
    """The task the store just appended: the highest seq on the ticket, in the same transaction."""
    task_id = (
        await db.execute(
            sa.select(TaskRow.id)
            .where(TaskRow.ticket_id == ticket_id)
            .order_by(TaskRow.seq.desc())
            .limit(1)
        )
    ).scalar_one()
    return str(task_id)


async def _run(app: FastAPI, call_id: uuid.UUID) -> None:
    try:
        await _summarise(app, call_id)
    except Exception:
        log.exception("call summary failed for call %s", call_id)
    finally:
        _in_flight(app).discard(call_id)


async def _summarise(app: FastAPI, call_id: uuid.UUID) -> None:
    async with SessionLocal() as db:
        call = await db.get(Call, call_id)
        if call is None or call.ended_at is None or call.summary_at is not None:
            return
        messages = await transcript_messages(db, call)
        reason = call.reason
    try:
        result = await app.state.llm.generate_json(
            tier="fast",
            system=SYSTEM,
            prompt=_prompt(reason, messages),
            schema=SummaryOutput,
            timeout_s=20,
        )
        output = result.value
    except Exception:
        log.warning("call summary model failed for call %s", call_id, exc_info=True)
        output = _fallback(messages)

    async with SessionLocal() as db:
        stored = await _store(app, db, call_id, output)
        if stored is None:
            return
        follow_ups, deliveries, conversation_id, claimer_id = stored
        await db.commit()
    if deliveries:
        await app.state.notifier.deliver(deliveries)
    payload = {"type": "call_summary", "call_id": str(call_id)}
    app.state.hub.publish(staff_conversation_topic(conversation_id), payload)
    if claimer_id is not None:
        app.state.hub.publish(f"user:{claimer_id}", payload)
    log.info("call %s summarised with %d follow-ups", call_id, len(follow_ups))


async def _store(
    app: FastAPI, db: AsyncSession, call_id: uuid.UUID, output: SummaryOutput
) -> tuple[list[FollowUp], list[PendingDelivery], uuid.UUID, uuid.UUID | None] | None:
    now = app.state.clock.now()
    call = (
        await db.execute(sa.select(Call).where(Call.id == call_id).with_for_update())
    ).scalar_one_or_none()
    if call is None or call.summary_at is not None:
        return None
    ticket = await db.get(Ticket, call.ticket_id)
    if ticket is None:
        return None

    follow_ups: list[FollowUp] = []
    notes: list[NotificationIn] = []
    store = PostgresTicketStore(db)
    for item in [f for f in output.follow_ups if f.team in TEAMS][:MAX_FOLLOW_UPS]:
        users = (await db.execute(sa.select(User.id).where(User.team == item.team))).scalars().all()
        for user_id in users:
            notes.append(
                NotificationIn(
                    user_id=user_id,
                    kind="call_follow_up",
                    title=f"Follow-up after a call on {ticket.title}",
                    body=item.reason,
                    link=f"/tickets/{ticket.id}",
                    ticket_id=ticket.id,
                    conversation_id=call.conversation_id,
                )
            )
        task_id: str | None = None
        if item.needs_call:
            await store.apply(
                [
                    AddTask(
                        ticket_id=ticket.id,
                        spec=TaskSpec(
                            team=item.team,
                            kind=TaskKind.info,
                            title=f"Call requested: {item.reason}",
                            blocks_closure=False,
                            priority=ticket.priority,
                        ),
                        cause="Requested in call summary",
                    )
                ],
                now,
                actor=EventActor.system,
                created_by=CreatedBy.agent,
            )
            task_id = await _newest_task_id(db, ticket.id)
        follow_ups.append(
            FollowUp(
                team=item.team,
                reason=item.reason,
                needs_call=item.needs_call,
                pinged=bool(users),
                task_id=task_id,
            )
        )

    call.summary = output.summary
    call.outcome = output.outcome
    call.follow_ups = [f.model_dump(mode="json") for f in follow_ups]
    call.summary_at = now
    await chat_repo.add_message(
        db,
        conversation_id=call.conversation_id,
        role=MessageRole.system,
        text=f"Call summary: {output.summary} Outcome: {output.outcome}",
        at=now,
        llm_meta={"kind": "call_summary"},
    )
    db.add(
        TicketEventRow(
            ticket_id=ticket.id,
            at=now,
            actor=EventActor.system,
            kind=TicketEventKind.note,
            cause="Call summary stored",
            data={"call_id": str(call_id)},
        )
    )
    deliveries = await app.state.notifier.record(db, notes, now=now)
    return follow_ups, deliveries, call.conversation_id, call.claimed_by_user_id
