import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db import chat_repo
from app.adapters.db.models import Message, Ticket, TicketEventRow
from app.adapters.db.ticket_store import PostgresTicketStore
from app.agent.decision import AgentDecision
from app.agent.guard import reply_problem
from app.agent.prompt import build_prompt, build_system
from app.agent.texts import FALLBACK_REPLY
from app.domain.emergency import is_emergency
from app.domain.enums import (
    ConversationOwner,
    CreatedBy,
    EventActor,
    MessageRole,
    TicketEventKind,
)
from app.domain.events import Analysis, EventKind, NormalizedEvent
from app.domain.playbook import Playbook
from app.domain.reconcile import reconcile
from app.domain.tasks import Case
from app.ports.llm import LLM, LLMError

LLM_TIMEOUT_S = 30
LLM_TIER = "fast"
TRIAGE_CATEGORIES = frozenset({"new_issue", "status_update", "resolution_signal", "needs_human"})
EMERGENCY_WHAT = "Guest reported a possible emergency"  # never the guest's own words
EMERGENCY_WHY = "A person needs to talk to the guest now."


async def _lock_turn(db: AsyncSession, reservation_id: str, unit_id: str | None) -> None:
    """Serialises turns that could open the same case: one lock per reservation and per unit.

    Transaction-scoped advisory locks work across workers; they are released at commit."""
    keys = [f"reservation:{reservation_id}"] + ([f"unit:{unit_id}"] if unit_id else [])
    for key in sorted(keys):
        await db.execute(sa.text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": key})


@dataclass(frozen=True)
class TurnResult:
    conversation_id: uuid.UUID
    guest_message: Message
    reply: Message | None  # None only when a human owns the conversation
    ticket_ids: list[uuid.UUID]


async def handle_guest_message(
    db: AsyncSession,
    *,
    llm: LLM,
    playbook: Playbook,
    reservation_id: str,
    text: str,
    now: datetime,
) -> TurnResult:
    """Runs one guest turn and commits it. Callers publish realtime events after this returns."""
    return await _turn(
        db, llm=llm, playbook=playbook, reservation_id=reservation_id, text=text, now=now
    )


async def _turn(
    db: AsyncSession,
    *,
    llm: LLM,
    playbook: Playbook,
    reservation_id: str,
    text: str,
    now: datetime,
) -> TurnResult:
    ctx = await chat_repo.reservation_context(db, reservation_id)
    await _lock_turn(db, ctx.reservation_id, ctx.unit_id)
    conversation = await chat_repo.ensure_conversation(db, reservation_id, ctx.language, now)
    history = await chat_repo.recent_messages(db, conversation.id)
    guest_message = await chat_repo.add_message(
        db, conversation_id=conversation.id, role=MessageRole.guest, text=text, at=now
    )
    conversation.updated_at = now
    human_owned = conversation.owner == ConversationOwner.human
    emergency = is_emergency(text, playbook.emergency.keywords)

    if human_owned and not emergency:
        await db.commit()
        return TurnResult(conversation.id, guest_message, None, [])

    store = PostgresTicketStore(db)
    candidates = await store.open_cases(reservation_id=ctx.reservation_id, unit_id=ctx.unit_id)
    event = NormalizedEvent(
        at=now,
        kind=EventKind.guest_message,
        source="guest",
        text=text,
        reservation_id=ctx.reservation_id,
        unit_id=ctx.unit_id,
    )

    usage: dict[str, Any] | None = None  # set only when the model was called
    decision: AgentDecision | None = None
    reply_kind = "text"
    if emergency:
        analysis = Analysis(category="emergency", summary=EMERGENCY_WHAT)
        reply_text = _emergency_text(playbook, ctx.language)
        reply_kind = "emergency"
    else:
        knowledge = await chat_repo.knowledge_for_scope(db, ctx.scope_ids)
        prompt = build_prompt(
            ctx=ctx,
            knowledge=knowledge,
            open_cases=candidates,
            history=history,
            text=text,
            now=now,
        )
        decision, usage = await _ask_model(llm, system=build_system(playbook), prompt=prompt)
        if decision is None:
            # The agent cannot answer: a person takes over (plan 3.3), on one untyped case.
            analysis = _fallback_analysis(text, candidates)
            reply_text = FALLBACK_REPLY[ctx.language]
            conversation.owner = ConversationOwner.human
            conversation.attention_reason = "agent_error"
        elif decision.category == "emergency":
            analysis = Analysis(category="emergency", summary=EMERGENCY_WHAT)
            reply_text = _emergency_text(playbook, ctx.language)
            reply_kind = "emergency"
        else:
            problem = reply_problem(decision.reply, playbook)
            if problem is not None or not decision.reply.strip():
                # The model's wording broke a rule (internal id, amount, promised time): the guest
                # gets the plain fallback and a person gets the case. The agent stays on.
                if usage is not None:
                    usage["guard"] = problem or "empty reply"
                analysis = _fallback_analysis(text, candidates)
                reply_text = FALLBACK_REPLY[ctx.language]
            else:
                analysis = _analysis_from_decision(decision, playbook, candidates, text)
                reply_text = decision.reply.strip()

    commands = reconcile(event, analysis, candidates, playbook, now)
    applied = await store.apply(commands, now, actor=EventActor.agent, created_by=CreatedBy.agent)
    ticket_ids = sorted(set(applied.created) | applied.touched, key=str)

    if analysis.category == "emergency":
        conversation.owner = ConversationOwner.human
        conversation.attention_reason = "emergency"
    await _record_tickets(
        db,
        ticket_ids=ticket_ids,
        conversation_id=conversation.id,
        analysis=analysis,
        decision=decision,
        guest_text=text,
        usage=usage,
        now=now,
    )

    reply: Message | None = None
    if not human_owned:  # a person already owns the chat: the alert is enough, no agent reply
        meta: dict[str, Any] = {"category": analysis.category, "kind": reply_kind}
        if usage is not None:
            meta.update(usage)
        reply = await chat_repo.add_message(
            db,
            conversation_id=conversation.id,
            role=MessageRole.agent,
            text=reply_text,
            at=now + timedelta(milliseconds=1),
            llm_meta=meta,
        )
    await db.commit()
    return TurnResult(conversation.id, guest_message, reply, ticket_ids)


def _emergency_text(playbook: Playbook, language: str) -> str:
    texts = playbook.emergency.guest_message
    return texts.get(language) or texts["en"]


async def _ask_model(
    llm: LLM, *, system: str, prompt: str
) -> tuple[AgentDecision | None, dict[str, Any]]:
    """Returns the decision (None on failure) and the usage record for this one call."""
    started = time.perf_counter()
    try:
        result = await llm.generate_json(
            tier=LLM_TIER,
            system=system,
            prompt=prompt,
            schema=AgentDecision,
            timeout_s=LLM_TIMEOUT_S,
        )
    except LLMError as e:
        return None, {
            "model": LLM_TIER,
            "input_tokens": 0,
            "output_tokens": 0,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "error": str(e),
        }
    return result.value, {
        "model": result.model,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "latency_ms": result.latency_ms,
        "error": None,
    }


def _analysis_from_decision(
    decision: AgentDecision, playbook: Playbook, candidates: list[Case], text: str
) -> Analysis:
    """Maps the model's answer onto the domain `Analysis`, guarding what reconcile relies on."""
    known_types = {c.id for c in playbook.case_types}
    case_type_id = decision.case_type_id if decision.case_type_id in known_types else None
    open_cases = [c for c in candidates if c.is_open]
    category = decision.category
    unmatched = case_type_id is not None and not any(
        c.case_type == case_type_id for c in open_cases
    )
    if category in ("status_update", "resolution_signal") and (not open_cases or unmatched):
        category = "needs_human"  # nothing of that type to update: a person looks at it
    if category == "question" and not decision.answered:
        category = "needs_human"  # the guest was told a colleague follows up: that is a case
    if category == "noise":
        case_type_id = None

    ticket_number = None
    if case_type_id is None and category in TRIAGE_CATEGORIES:
        untyped = next((c for c in open_cases if c.case_type is None), None)
        if untyped is not None:
            ticket_number = untyped.number  # keep an untyped open case instead of a duplicate

    return Analysis(
        category=category,
        case_type_id=case_type_id,
        ticket_number=ticket_number,
        summary=decision.summary.strip() or text[:200],
    )


def _fallback_analysis(text: str, candidates: list[Case]) -> Analysis:
    """A needs-a-person triage that reuses one untyped open case instead of opening another."""
    untyped = next((c for c in candidates if c.is_open and c.case_type is None), None)
    return Analysis(
        category="needs_human",
        summary=text[:200],
        ticket_number=untyped.number if untyped else None,
    )


async def _record_tickets(
    db: AsyncSession,
    *,
    ticket_ids: list[uuid.UUID],
    conversation_id: uuid.UUID,
    analysis: Analysis,
    decision: AgentDecision | None,
    guest_text: str,
    usage: dict[str, Any] | None,
    now: datetime,
) -> None:
    """Links touched cases to the conversation, sets what/why and logs model usage per ticket."""
    if not ticket_ids:
        return
    write_state = analysis.category in TRIAGE_CATEGORIES | {"emergency"}
    if usage is not None and usage["error"] is not None:
        what = f"Guest wrote a message that the agent could not process: {guest_text[:200]}"
        why = "The automatic reply failed, so a colleague needs to answer the guest."
    elif analysis.category == "emergency":
        what, why = EMERGENCY_WHAT, EMERGENCY_WHY  # no health details from the model
    elif decision is not None:
        what, why = decision.what.strip(), decision.why.strip()
    else:
        what, why = analysis.summary, ""

    for ticket_id in ticket_ids:
        ticket = await db.get(Ticket, ticket_id)
        if ticket is None:
            continue
        if ticket.conversation_id is None:
            ticket.conversation_id = conversation_id
        if write_state and (what or why):
            prior = ticket.state or {}
            ticket.state = {
                "what": what or prior.get("what", ""),
                "why": why or prior.get("why", ""),
            }
        if usage is None:
            continue
        data = {"category": analysis.category, **usage}
        db.add(
            TicketEventRow(
                id=uuid.uuid4(),
                ticket_id=ticket_id,
                at=now,
                actor=EventActor.agent,
                kind=TicketEventKind.agent_turn,
                cause=f"Agent turn ({analysis.category})",
                data=data,
            )
        )
        if usage["error"] is not None:
            db.add(
                TicketEventRow(
                    id=uuid.uuid4(),
                    ticket_id=ticket_id,
                    at=now,
                    actor=EventActor.agent,
                    kind=TicketEventKind.agent_error,
                    cause="Model call failed; guest got the fallback reply",
                    data={"error": usage["error"]},
                )
            )
    await db.flush()
