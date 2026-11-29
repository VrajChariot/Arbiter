"""Voice-call intervention: a guest on a live call rings staff until a person takes it (7.2 B4).

Every function runs inside the caller's transaction and returns what the route must publish.
Call timestamps come from the database clock, so the ring timer runs in real time even when the
app clock is simulated.
"""

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db import chat_repo
from app.adapters.db.models import Call, Conversation, Message, Ticket, TicketEventRow, User
from app.adapters.db.ticket_store import PostgresTicketStore
from app.agent.texts import (
    CALL_BRIDGE_REPLY,
    CALL_NOBODY_FREE_REPLY,
    CALL_STILL_CONNECTING_REPLY,
    language_or_default,
)
from app.domain.auth import Role, StaffMe
from app.domain.calls import GuestCallView, RingingCall, RtcSignal, StaffCallView
from app.domain.chat import ChatMessage
from app.domain.enums import (
    CallState,
    ConversationOwner,
    CreatedBy,
    EventActor,
    MessageRole,
    Priority,
    TaskKind,
    TicketEventKind,
)
from app.domain.reconcile import AddTask
from app.domain.tasks import TaskSpec
from app.ports.notifier import NotificationIn, Notifier, PendingDelivery
from app.realtime.hub import Hub
from app.use_cases import call_summary, ownership
from app.use_cases.guest_owner import guest_comms_users, staff_recipients_for_ticket
from app.use_cases.ownership import ConsoleConflict, ConsoleNotFound

RING_STAGE_AT_S = (0, 20, 45)
SAYS_NOW_CHARS = 160
CALLBACK_CAUSE = "Call not answered within 45 s"
RING_PRIORITIES = frozenset({Priority.high, Priority.urgent})


class CallForbidden(Exception):
    """The caller is not in this call's ring audience (HTTP 403)."""


@dataclass(frozen=True)
class CallChange:
    """What changed on a call, to publish after commit."""

    call_id: uuid.UUID
    conversation_id: uuid.UUID
    ticket_id: uuid.UUID
    state: CallState
    staff_user_ids: list[uuid.UUID]
    claimed_by_name: str | None = None
    messages: list[Message] = field(default_factory=list)


async def live_call(db: AsyncSession, conversation_id: uuid.UUID, *, lock: bool) -> Call | None:
    stmt = sa.select(Call).where(
        Call.conversation_id == conversation_id, Call.state != CallState.ended
    )
    if lock:
        stmt = stmt.with_for_update()
    return (await db.execute(stmt)).scalar_one_or_none()


async def max_message_seq(db: AsyncSession, conversation_id: uuid.UUID) -> int:
    """The newest message seq in the conversation, 0 when it has none.

    Message seq comes from one global identity, so every message written after this mark has a
    larger seq. Transcripts use these marks, not timestamps: the app clock may be simulated.
    """
    newest = await db.scalar(
        sa.select(sa.func.max(Message.seq)).where(Message.conversation_id == conversation_id)
    )
    return newest or 0


async def _first_seq(db: AsyncSession, conversation_id: uuid.UUID) -> int:
    """Where a new call's transcript starts.

    A call begun on a new request is only registered once its first spoken line has opened the
    ticket, so that opening line is already stored. When the thread has no earlier call and starts
    with a voice message, the window opens just before it.
    """
    earlier = await db.scalar(
        sa.select(sa.func.count()).select_from(Call).where(Call.conversation_id == conversation_id)
    )
    if earlier:
        return await max_message_seq(db, conversation_id)
    first = (
        await db.execute(
            sa.select(Message.seq, Message.llm_meta)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.seq)
            .limit(1)
        )
    ).first()
    if first is not None and (first.llm_meta or {}).get("channel") == "voice":
        return first.seq - 1
    return await max_message_seq(db, conversation_id)


async def start(
    db: AsyncSession, *, conversation_id: uuid.UUID, ticket_id: uuid.UUID
) -> tuple[Call, CallChange | None]:
    """Opens the guest's call. When a voice turn already decided staff must ring, before this call
    existed, it starts ringing at once and the change is returned for the route to publish."""
    existing = await live_call(db, conversation_id, lock=True)
    if existing is not None:
        return existing, None
    conversation = await db.get(Conversation, conversation_id)
    assert conversation is not None
    human = conversation.owner == ConversationOwner.human and conversation.owner_user_id is not None
    call = Call(
        conversation_id=conversation_id,
        ticket_id=ticket_id,
        state=CallState.human if human else CallState.agent,
        reason=None,
        emergency=False,
        ring_stage=0,
        declined_user_ids=[],
        guard_blocks=0,
        claimed_by_user_id=conversation.owner_user_id if human else None,
        first_seq=await _first_seq(db, conversation_id),
        claimed_at=sa.func.now() if human else None,
    )
    db.add(call)
    await db.flush()
    pending = conversation.ring_pending
    conversation.ring_pending = False
    if not pending or call.state != CallState.agent:
        return call, None
    reason = conversation.attention_reason or "guest_asked"
    change = await escalate(
        db, call, reason=reason, emergency=reason == "emergency", now=None, speak_bridge=False
    )
    return call, change


async def _clear_ring_pending(db: AsyncSession, conversation_id: uuid.UUID) -> None:
    """A person took over, handed back or the call ended: no ring is waiting any more."""
    conversation = await db.get(Conversation, conversation_id)
    if conversation is not None:
        conversation.ring_pending = False


async def _rung(db: AsyncSession, call: Call) -> list[User]:
    """Everyone the call has rung so far, decliners included."""
    stage = 2 if call.emergency else call.ring_stage
    people: dict[uuid.UUID, User] = {
        u.id: u
        for u in await staff_recipients_for_ticket(db, call.ticket_id, include_managers=False)
    }
    if stage >= 1:
        people.update({u.id: u for u in await guest_comms_users(db)})
    if stage >= 2:
        managers = await db.execute(
            sa.select(User).where(User.role == Role.manager, User.password_hash.is_not(None))
        )
        people.update({u.id: u for u in managers.scalars().all()})
    return sorted(people.values(), key=lambda u: u.name)


async def _rung_ids(db: AsyncSession, call: Call) -> list[uuid.UUID]:
    """Who gets the call's events: the rung audience, plus whoever holds the call."""
    ids = [u.id for u in await _rung(db, call)]
    if call.claimed_by_user_id is not None and call.claimed_by_user_id not in ids:
        ids.append(call.claimed_by_user_id)
    return ids


async def audience(db: AsyncSession, call: Call) -> list[User]:
    """Who can take the call now: the rung audience minus those who declined."""
    declined = set(call.declined_user_ids)
    return [u for u in await _rung(db, call) if str(u.id) not in declined]


async def _ring_line(db: AsyncSession, call: Call, stage: int, now) -> Message:
    conversation = await db.get(Conversation, call.conversation_id)
    assert conversation is not None
    texts = (CALL_BRIDGE_REPLY, CALL_STILL_CONNECTING_REPLY, CALL_NOBODY_FREE_REPLY)
    message = await chat_repo.add_message(
        db,
        conversation_id=call.conversation_id,
        role=MessageRole.agent,
        text=texts[stage][language_or_default(conversation.language)],
        at=now,
        llm_meta={"kind": "call_ring", "channel": "voice"},
    )
    if stage == 2:
        callback = AddTask(
            ticket_id=call.ticket_id,
            spec=TaskSpec(
                team="guest_comms",
                kind=TaskKind.guest_contact,
                title="Call the guest back: nobody answered their call",
                blocks_closure=False,
                priority=Priority.high,
            ),
            cause=CALLBACK_CAUSE,
        )
        await PostgresTicketStore(db).apply(
            [callback], now, actor=EventActor.system, created_by=CreatedBy.system
        )
    return message


def _change(
    call: Call,
    staff_user_ids: list[uuid.UUID],
    *,
    claimed_by_name: str | None = None,
    messages: list[Message] | None = None,
) -> CallChange:
    return CallChange(
        call_id=call.id,
        conversation_id=call.conversation_id,
        ticket_id=call.ticket_id,
        state=call.state,
        staff_user_ids=staff_user_ids,
        claimed_by_name=claimed_by_name,
        messages=messages or [],
    )


async def escalate(
    db: AsyncSession,
    call: Call,
    *,
    reason: str,
    emergency: bool,
    now,
    speak_bridge: bool,
) -> CallChange | None:
    if call.state != CallState.agent:
        return None
    call.state = CallState.needs_human
    call.reason = reason
    call.emergency = emergency
    call.needs_human_at = sa.func.now()
    call.ring_stage = 0
    call.declined_user_ids = []
    call.guard_blocks = 0
    messages = [await _ring_line(db, call, 0, now)] if speak_bridge else []
    return _change(call, await _rung_ids(db, call), messages=messages)


def rings_staff(
    *,
    emergency: bool = False,
    agent_error: bool = False,
    guest_asked: bool = False,
    relocation_needs_person: bool = False,
    escalation_applies: bool = False,
    priority: Priority = Priority.medium,
) -> bool:
    """Whether a handoff on a live call rings staff, or the agent stays on and a colleague
    follows up in writing. A call rings for danger, a broken agent, a guest who asks for a person,
    a relocation only a person can do, a playbook escalation rule that applies, and a high or
    urgent case. Routine follow-ups (information outside the menu, low or medium priority) do not.
    Two guard-blocked turns in a row ring on their own, see `on_turn`."""
    return (
        emergency
        or agent_error
        or guest_asked
        or relocation_needs_person
        or escalation_applies
        or priority in RING_PRIORITIES
    )


async def on_turn(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    handoff_reason: str | None,
    ring: bool,
    guard_blocked: bool,
    emergency: bool,
    now,
) -> CallChange | None:
    """Moves a live call after a voice turn. `ring` is `rings_staff` for this turn's handoff."""
    call = await live_call(db, conversation_id, lock=True)
    if call is None or call.state != CallState.agent:
        return None
    if guard_blocked:
        call.guard_blocks += 1
        if call.guard_blocks < 2:
            return None
        conversation = await db.get(Conversation, conversation_id)
        assert conversation is not None
        if conversation.attention_reason is None:
            conversation.attention_reason = "guard_blocked"
        return await escalate(
            db, call, reason="guard_blocked", emergency=False, now=now, speak_bridge=False
        )
    call.guard_blocks = 0
    if handoff_reason is None or not ring:
        return None
    return await escalate(
        db, call, reason=handoff_reason, emergency=emergency, now=now, speak_bridge=False
    )


async def request_person(db: AsyncSession, call: Call, *, now) -> CallChange | None:
    if call.state != CallState.agent:
        return None
    conversation = await db.get(Conversation, call.conversation_id)
    assert conversation is not None
    if conversation.attention_reason is None:
        conversation.attention_reason = "guest_asked"
    return await escalate(
        db, call, reason="guest_asked", emergency=False, now=now, speak_bridge=True
    )


def _needs_human_at(call: Call) -> datetime:
    """A call in needs_human always has its timestamp: it is set on the transition."""
    if call.needs_human_at is None:
        raise RuntimeError(f"call {call.id} is ringing without needs_human_at")
    return call.needs_human_at


async def _ringing_view(db: AsyncSession, call: Call) -> RingingCall:
    ticket = await db.get(Ticket, call.ticket_id)
    assert ticket is not None
    conversation = await db.get(Conversation, call.conversation_id)
    assert conversation is not None
    context = await chat_repo.reservation_context(db, conversation.reservation_id)
    card = conversation.handoff_card or {}
    says_now = (
        await db.execute(
            sa.select(Message)
            .where(
                Message.conversation_id == call.conversation_id,
                Message.role == MessageRole.guest,
                Message.llm_meta["channel"].as_string() == "voice",
            )
            .order_by(Message.seq.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return RingingCall(
        call_id=str(call.id),
        ticket_id=str(ticket.id),
        ticket_number=ticket.number,
        guest_name=context.guest_first_name,
        unit_name=context.unit_name,
        language=conversation.language,
        reason=call.reason or "",
        problem=card.get("problem"),
        tried=card.get("tried"),
        says_now=says_now.text[:SAYS_NOW_CHARS] if says_now is not None else None,
        needs_human_at=_needs_human_at(call),
        emergency=call.emergency,
    )


async def ringing_for(db: AsyncSession, me: StaffMe) -> list[RingingCall]:
    rows = (
        (
            await db.execute(
                sa.select(Call)
                .where(Call.state == CallState.needs_human)
                .order_by(Call.emergency.desc(), Call.needs_human_at)
            )
        )
        .scalars()
        .all()
    )
    out: list[RingingCall] = []
    for call in rows:
        if me.id in {u.id for u in await audience(db, call)}:
            out.append(await _ringing_view(db, call))
    return out


async def claim(
    db: AsyncSession, call_id: uuid.UUID, me: StaffMe, now, *, notifier: Notifier
) -> tuple[CallChange, list[PendingDelivery]]:
    call = (
        await db.execute(sa.select(Call).where(Call.id == call_id).with_for_update())
    ).scalar_one_or_none()
    if call is None or call.state == CallState.ended:
        raise ConsoleNotFound("This call is gone")
    if call.state == CallState.human:
        if call.claimed_by_user_id == me.id:
            return _change(call, await _rung_ids(db, call), claimed_by_name=me.name), []
        claimer = await db.get(User, call.claimed_by_user_id)
        raise ConsoleConflict(f"{claimer.name if claimer else 'a colleague'} took it")
    if call.state != CallState.needs_human:
        raise ConsoleConflict("This call no longer needs a person")
    if me.id not in {u.id for u in await audience(db, call)}:
        raise CallForbidden

    notes = (await ownership.takeover(db, call.conversation_id, me, now)).notes
    call.state = CallState.human
    call.claimed_by_user_id = me.id
    call.claimed_at = sa.func.now()

    ticket = await db.get(Ticket, call.ticket_id)
    assert ticket is not None
    previous = ticket.guest_owner_user_id
    deliveries: list[PendingDelivery] = []
    if me.role == Role.specialist and previous != me.id:
        ticket.guest_owner_user_id = me.id
        db.add(
            TicketEventRow(
                ticket_id=ticket.id,
                at=now,
                actor=EventActor.human,
                actor_user_id=me.id,
                kind=TicketEventKind.assigned,
                cause=f"Took the call: {me.name}",
                data={"role": "guest_owner", "user_id": str(me.id), "via": "call"},
            )
        )
        if previous is not None:
            deliveries = await notifier.record(
                db,
                [
                    NotificationIn(
                        user_id=previous,
                        kind="call_taken",
                        title=f"{me.name} took the call on ARB-{ticket.number}",
                        body=ticket.title,
                        link=f"/tickets/{ticket.id}",
                        ticket_id=ticket.id,
                        conversation_id=call.conversation_id,
                    )
                ],
                now=now,
            )
    change = _change(call, await _rung_ids(db, call), claimed_by_name=me.name, messages=notes)
    return change, deliveries


async def decline(db: AsyncSession, call_id: uuid.UUID, me: StaffMe, now) -> CallChange | None:
    call = (
        await db.execute(sa.select(Call).where(Call.id == call_id).with_for_update())
    ).scalar_one_or_none()
    if call is None or call.state == CallState.ended:
        raise ConsoleNotFound("This call is gone")
    if call.state != CallState.needs_human:
        return None
    if me.id not in {u.id for u in await audience(db, call)}:
        return None
    call.declined_user_ids = [*call.declined_user_ids, str(me.id)]
    messages: list[Message] = []
    if not await audience(db, call) and call.ring_stage < 2:
        call.ring_stage += 1
        messages.append(await _ring_line(db, call, call.ring_stage, now))
    return _change(call, await _rung_ids(db, call), messages=messages)


async def after_takeover(
    db: AsyncSession, conversation_id: uuid.UUID, me: StaffMe
) -> CallChange | None:
    await _clear_ring_pending(db, conversation_id)
    call = await live_call(db, conversation_id, lock=True)
    if call is None or call.state not in (CallState.agent, CallState.needs_human):
        return None
    staff = await _rung_ids(db, call)
    call.state = CallState.human
    call.claimed_by_user_id = me.id
    call.claimed_at = sa.func.now()
    return _change(call, staff, claimed_by_name=me.name)


async def after_handback(db: AsyncSession, conversation_id: uuid.UUID) -> CallChange | None:
    await _clear_ring_pending(db, conversation_id)
    call = await live_call(db, conversation_id, lock=True)
    if call is None or call.state != CallState.human:
        return None
    staff = await _rung_ids(db, call)
    call.state = CallState.agent
    call.claimed_by_user_id = None
    call.reason = None
    call.emergency = False
    call.declined_user_ids = []
    call.ring_stage = 0
    call.guard_blocks = 0
    return _change(call, staff)


async def end(db: AsyncSession, call: Call) -> CallChange:
    await _clear_ring_pending(db, call.conversation_id)
    staff = await _rung_ids(db, call)
    call.state = CallState.ended
    call.ended_at = sa.func.now()
    call.last_seq = await max_message_seq(db, call.conversation_id)
    return _change(call, staff)


async def ring_tick(db: AsyncSession, *, now) -> list[CallChange]:
    """Widens rings and speaks the highest guest line reached since the last tick."""
    elapsed = sa.extract("epoch", sa.func.now() - Call.needs_human_at)
    rows = (
        await db.execute(
            sa.select(Call, elapsed)
            .where(Call.state == CallState.needs_human)
            .with_for_update(skip_locked=True, of=Call)
        )
    ).all()
    changes: list[CallChange] = []
    for call, seconds in rows:
        reached = 2 if seconds >= RING_STAGE_AT_S[2] else 1 if seconds >= RING_STAGE_AT_S[1] else 0
        target = max(call.ring_stage, reached)
        if target > call.ring_stage:
            call.ring_stage = target
            message = await _ring_line(db, call, target, now)
            changes.append(_change(call, await _rung_ids(db, call), messages=[message]))
    return changes


async def guest_view(db: AsyncSession, conversation_id: uuid.UUID) -> GuestCallView | None:
    call = await live_call(db, conversation_id, lock=False)
    if call is None:
        return None
    person_name = None
    if call.state == CallState.human and call.claimed_by_user_id is not None:
        claimer = await db.get(User, call.claimed_by_user_id)
        if claimer is not None:
            person_name = claimer.name.split()[0]
    return GuestCallView(id=str(call.id), state=call.state, person_name=person_name)


def publish_call_change(hub: Hub, change: CallChange) -> None:
    conversation_topic = f"conversation:{change.conversation_id}"
    for message in change.messages:
        chat = ChatMessage(id=str(message.id), role=message.role, text=message.text, at=message.at)
        hub.publish(
            conversation_topic, {"type": "message", "message": chat.model_dump(mode="json")}
        )
    hub.publish(
        conversation_topic,
        {"type": "call", "call_id": str(change.call_id), "state": change.state.value},
    )
    for user_id in change.staff_user_ids:
        event: dict = {"type": "call", "call_id": str(change.call_id), "state": change.state.value}
        if change.claimed_by_name is not None:
            event["claimed_by_name"] = change.claimed_by_name
        hub.publish(f"user:{user_id}", event)
    hub.publish("board", {"type": "ticket", "ticket_id": str(change.ticket_id)})


RTC_PAYLOAD_MAX_BYTES = 16 * 1024
RECENT_ENDED_WINDOW = timedelta(minutes=30)


async def staff_view(db: AsyncSession, call: Call) -> StaffCallView:
    claimer = await db.get(User, call.claimed_by_user_id) if call.claimed_by_user_id else None
    return StaffCallView(
        call_id=str(call.id),
        ticket_id=str(call.ticket_id),
        conversation_id=str(call.conversation_id),
        state=call.state,
        claimed_by_id=str(call.claimed_by_user_id) if call.claimed_by_user_id else None,
        claimed_by_name=claimer.name if claimer else None,
        started_at=call.started_at,
        claimed_at=call.claimed_at,
        ended_at=call.ended_at,
        summary_ready=call.summary_at is not None,
    )


async def recent_call(db: AsyncSession, conversation_id: uuid.UUID) -> Call | None:
    """The conversation's live call, else its latest call that ended within the last 30 minutes."""
    cutoff = sa.func.now() - RECENT_ENDED_WINDOW
    stmt = (
        sa.select(Call)
        .where(
            Call.conversation_id == conversation_id,
            sa.or_(Call.state != CallState.ended, Call.ended_at >= cutoff),
        )
        .order_by(Call.started_at.desc())
        .limit(1)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


def rtc_event(call_id: uuid.UUID, sender: str, signal: RtcSignal) -> dict[str, Any]:
    return {
        "type": "rtc",
        "call_id": str(call_id),
        "from": sender,
        "kind": signal.kind,
        "payload": signal.payload,
    }


def rtc_too_large(signal: RtcSignal) -> bool:
    """The relay carries SDP and ICE only; a payload past the cap is not a signalling step."""
    return len(json.dumps(signal.payload).encode()) > RTC_PAYLOAD_MAX_BYTES


def summarize_after_end(app: FastAPI, call_id: uuid.UUID) -> None:
    """Hands an ended call to the copilot summary. Call after commit so it reads the final rows."""
    call_summary.on_call_ended(app, call_id)
