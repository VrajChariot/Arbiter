import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db import chat_repo
from app.adapters.db.models import Message, Ticket, TicketEventRow, User
from app.adapters.db.ticket_store import PostgresTicketStore
from app.agent.decision import AgentDecision, HandoffCard
from app.agent.guard import reply_problem
from app.agent.prompt import build_prompt, build_system, build_web_followup_prompt
from app.agent.texts import FALLBACK_REPLY, HANDOFF_REPLY
from app.domain.auth import Role
from app.domain.emergency import is_emergency
from app.domain.enums import (
    ConversationOwner,
    CreatedBy,
    EventActor,
    MessageRole,
    Priority,
    TicketEventKind,
)
from app.domain.events import Analysis, EventKind, NormalizedEvent, PriorityOverride
from app.domain.playbook import CaseType, Playbook
from app.domain.reconcile import Command, reconcile
from app.domain.tasks import Case
from app.ports.llm import LLM, LLMError, Tier
from app.ports.notifier import NotificationIn, Notifier, PendingDelivery
from app.ports.web_lookup import WebLookup
from app.use_cases.assign import assign_tasks
from app.use_cases.field import assignment_items
from app.use_cases.holds import place_holds_for_case
from app.use_cases.ownership import consume_agent_notes
from app.use_cases.relocation import RelocationOutcome, relocation_turn

LLM_TIMEOUT_S = 30
LOW_CONFIDENCE = 0.6
TRIAGE_CATEGORIES = frozenset({"new_issue", "status_update", "resolution_signal", "needs_human"})
INFO_CASE_IDS = frozenset({"house_info", "checkin_instructions", "local_tip"})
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
    deliveries: list[PendingDelivery] = field(default_factory=list)


async def handle_guest_message(
    db: AsyncSession,
    *,
    llm: LLM,
    playbook: Playbook,
    reservation_id: str,
    text: str,
    now: datetime,
    web_lookup: WebLookup | None = None,
    notifier: Notifier | None = None,
    channel: str = "chat",
) -> TurnResult:
    """Runs one guest turn and commits it. Callers publish realtime events after this returns."""
    return await _turn(
        db,
        llm=llm,
        playbook=playbook,
        reservation_id=reservation_id,
        text=text,
        now=now,
        web_lookup=web_lookup,
        notifier=notifier,
        channel=channel,
    )


def _always_escalates(case_type: CaseType | None) -> bool:
    if case_type is None:
        return False
    return any(rule.strip().lower().startswith("always:") for rule in case_type.escalate_when)


async def _turn(
    db: AsyncSession,
    *,
    llm: LLM,
    playbook: Playbook,
    reservation_id: str,
    text: str,
    now: datetime,
    web_lookup: WebLookup | None,
    notifier: Notifier | None,
    channel: str,
) -> TurnResult:
    ctx = await chat_repo.reservation_context(db, reservation_id)
    await _lock_turn(db, ctx.reservation_id, ctx.unit_id)
    conversation = await chat_repo.ensure_conversation(db, reservation_id, ctx.language, now)
    history = await chat_repo.recent_messages(db, conversation.id)
    guest_message = await chat_repo.add_message(
        db,
        conversation_id=conversation.id,
        role=MessageRole.guest,
        text=text,
        at=now,
        llm_meta={"channel": channel},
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

    usages: list[dict[str, Any]] = []
    decision: AgentDecision | None = None
    reply_kind = "text"
    guard_blocked = False
    lock_to_human = False  # True only when the agent must stop replying on future turns
    handoff_card: HandoffCard | None = None
    handoff_reason: str | None = None

    if emergency:
        analysis = Analysis(category="emergency", summary=EMERGENCY_WHAT)
        reply_text = _emergency_text(playbook, ctx.language)
        reply_kind = "emergency"
        handoff_reason = "emergency"
        handoff_card = _emergency_card()
        lock_to_human = True
    else:
        knowledge = await chat_repo.knowledge_for_scope(db, ctx.scope_ids)
        system = build_system(playbook)
        prompt = build_prompt(
            ctx=ctx,
            knowledge=knowledge,
            open_cases=candidates,
            history=history,
            text=text,
            now=now,
        )
        notes = await consume_agent_notes(db, conversation.id)
        if notes:
            prompt += "\n\nStaff notes for this turn:\n" + "\n".join(f"- {n}" for n in notes)
        decision, first_usage = await _ask_model(llm, tier="fast", system=system, prompt=prompt)
        usages.append(first_usage)

        if decision is not None and decision.category != "emergency":
            # Plan 4.1 step 3: low confidence or untyped new_issue escalates to the strong tier.
            if decision.confidence < LOW_CONFIDENCE or (
                decision.category == "new_issue" and not decision.case_type_id.strip()
            ):
                strong_dec, strong_usage = await _ask_model(
                    llm, tier="strong", system=system, prompt=prompt
                )
                usages.append(strong_usage)
                if strong_dec is not None:
                    decision = strong_dec

            # Plan 4.1 step 2: at most one Tavily lookup when the playbook allows web search.
            matched_ct = playbook.case(decision.case_type_id) if decision.case_type_id else None
            if (
                decision.web_search.strip()
                and matched_ct is not None
                and matched_ct.allow_web_search
                and web_lookup is not None
            ):
                web_results = await web_lookup.search(decision.web_search.strip(), max_results=5)
                if web_results:
                    web_prompt = build_web_followup_prompt(
                        prompt, decision.web_search.strip(), web_results, matched_ct
                    )
                    web_dec, web_usage = await _ask_model(
                        llm, tier="fast", system=system, prompt=web_prompt
                    )
                    usages.append(web_usage)
                    if web_dec is not None:
                        decision = web_dec

        if decision is None:
            # The agent cannot answer: a person takes over (plan 3.3), on one untyped case.
            analysis = _fallback_analysis(text, candidates)
            reply_text = FALLBACK_REPLY[ctx.language]
            handoff_reason = "agent_error"
            lock_to_human = True
            handoff_card = HandoffCard(
                problem=f"Automatic reply failed on guest message: {text[:120]}",
                tried="Sent fallback apology and opened a case.",
                recommendation="Read the guest message and reply directly.",
            )
        elif decision.category == "emergency":
            analysis = Analysis(category="emergency", summary=EMERGENCY_WHAT)
            reply_text = _emergency_text(playbook, ctx.language)
            reply_kind = "emergency"
            handoff_reason = "emergency"
            handoff_card = _emergency_card()
            lock_to_human = True
        else:
            conversation.agent_confidence = decision.confidence
            conversation.guest_frustration = decision.guest_frustration
            problem = reply_problem(decision.reply, playbook)
            if problem is not None or not decision.reply.strip():
                # The model's wording broke a rule (internal id, amount, promised time): the guest
                # gets the plain fallback and a person gets the case. The agent stays on.
                guard_blocked = True
                usages[-1]["guard"] = problem or "empty reply"
                analysis = _fallback_analysis(text, candidates)
                reply_text = FALLBACK_REPLY[ctx.language]
            else:
                matched_ct = playbook.case(decision.case_type_id) if decision.case_type_id else None
                blocked_by_playbook = (
                    matched_ct is not None
                    and not matched_ct.agent_may_resolve
                    and decision.category == "question"
                    and matched_ct.id in INFO_CASE_IDS
                )
                analysis = _analysis_from_decision(decision, playbook, candidates, text)
                if blocked_by_playbook and matched_ct is not None:
                    reply_text = HANDOFF_REPLY[ctx.language]
                    handoff_reason = (
                        decision.handoff_reason.strip()
                        or f"Playbook: {matched_ct.id} requires a person"
                    )
                    lock_to_human = True
                else:
                    reply_text = decision.reply.strip()
                    # Resolution signals and plain noise clear stale attention instead of
                    # re-escalating a problem the guest says is already solved.
                    if analysis.category not in ("resolution_signal", "noise") and (
                        decision.needs_human
                        or bool(decision.handoff_reason.strip())
                        or analysis.category == "needs_human"
                        or _always_escalates(matched_ct)
                    ):
                        handoff_reason = (
                            decision.handoff_reason.strip()
                            or (f"Playbook escalation: {matched_ct.id}" if matched_ct else "")
                            or "needs_human"
                        )
                if handoff_reason is not None:
                    handoff_card = _build_handoff_card(decision, analysis, text)

    commands = reconcile(event, analysis, candidates, playbook, now)
    applied = await store.apply(commands, now, actor=EventActor.agent, created_by=CreatedBy.agent)
    ticket_ids = sorted(set(applied.created) | applied.touched, key=str)

    hold_flags: list[Command] = []
    for created_id in applied.created:
        created_case = await store.get_case(created_id)
        if created_case is not None:
            hold_flags.extend(await place_holds_for_case(db, created_case, playbook, now))
    if hold_flags:
        await store.apply(hold_flags, now, actor=EventActor.agent, created_by=CreatedBy.agent)
    assigned = await assign_tasks(db, ticket_ids, now=now)
    relocation: RelocationOutcome | None = None
    if decision is not None and not guard_blocked and not emergency and not human_owned:
        relocation = await relocation_turn(
            db,
            playbook=playbook,
            reservation_id=reservation_id,
            language=ctx.language,
            decision=decision,
            ticket_ids=ticket_ids,
            store=store,
            notifier=notifier,
            now=now,
        )
    if relocation is not None:
        if relocation.reply_text is not None:
            reply_text = relocation.reply_text
        if relocation.handoff_reason is not None:
            handoff_reason = relocation.handoff_reason
            handoff_card = relocation.handoff_card

    if handoff_reason is not None and not guard_blocked:
        if lock_to_human:
            conversation.owner = ConversationOwner.human
        conversation.attention_reason = handoff_reason
        if handoff_card is not None:
            conversation.handoff_card = handoff_card.model_dump()
    elif analysis.category == "resolution_signal":
        conversation.attention_reason = None

    await _record_tickets(
        db,
        ticket_ids=ticket_ids,
        conversation_id=conversation.id,
        analysis=analysis,
        decision=decision,
        guest_text=text,
        usages=usages,
        handoff_reason=handoff_reason if not guard_blocked else None,
        handoff_card=handoff_card if not guard_blocked else None,
        now=now,
    )

    deliveries: list[PendingDelivery] = []
    if notifier is not None and assigned:
        deliveries += await notifier.record(db, await assignment_items(db, assigned), now=now)
    if notifier is not None and handoff_reason is not None and not guard_blocked:
        deliveries += await _notify_staff(
            db,
            notifier=notifier,
            kind="emergency" if analysis.category == "emergency" else "handoff",
            unit_name=ctx.unit_name,
            reason=handoff_reason,
            card=handoff_card,
            conversation_id=conversation.id,
            ticket_id=ticket_ids[0] if ticket_ids else None,
            include_managers=analysis.category == "emergency",
            now=now,
        )
    if relocation is not None:
        deliveries += relocation.deliveries

    reply: Message | None = None
    if not human_owned:  # a person already owns the chat: the alert is enough, no agent reply
        meta: dict[str, Any] = {
            "category": analysis.category,
            "kind": reply_kind,
            "ticket_ids": [str(tid) for tid in ticket_ids],
        }
        if usages:
            meta.update(_merge_usages(usages))
        reply = await chat_repo.add_message(
            db,
            conversation_id=conversation.id,
            role=MessageRole.agent,
            text=reply_text,
            at=now + timedelta(milliseconds=1),
            llm_meta=meta,
        )
    if relocation is not None and not human_owned:
        for i, extra in enumerate(relocation.extra_texts, start=2):
            await chat_repo.add_message(
                db,
                conversation_id=conversation.id,
                role=MessageRole.agent,
                text=extra,
                at=now + timedelta(milliseconds=i),
                llm_meta={"category": analysis.category, "kind": "relocation"},
            )
    await db.commit()
    return TurnResult(conversation.id, guest_message, reply, ticket_ids, deliveries)


def _emergency_text(playbook: Playbook, language: str) -> str:
    texts = playbook.emergency.guest_message
    return texts.get(language) or texts["en"]


def _emergency_card() -> HandoffCard:
    return HandoffCard(
        problem=EMERGENCY_WHAT,
        tried="Sent emergency 112 instructions in the guest's language.",
        recommendation="Contact the guest immediately and alert Property Management on call.",
    )


def _build_handoff_card(
    decision: AgentDecision, analysis: Analysis, guest_text: str
) -> HandoffCard:
    problem = (
        decision.what.strip() or decision.summary.strip() or analysis.summary or guest_text[:140]
    )
    tried = decision.tried.strip() or "Answered the guest and opened a case for follow-up."
    rec = (
        decision.recommendation.strip()
        or decision.why.strip()
        or "Review the case and reply to the guest."
    )
    return HandoffCard(problem=problem, tried=tried, recommendation=rec)


def _sum_costs(usages: list[dict[str, Any]]) -> float | None:
    costs = [u["cost_usd"] for u in usages if u.get("cost_usd") is not None]
    return round(sum(costs), 10) if costs else None


def _merge_usages(usages: list[dict[str, Any]]) -> dict[str, Any]:
    last = usages[-1]
    merged: dict[str, Any] = {
        "model": last["model"],
        "input_tokens": sum(int(u.get("input_tokens") or 0) for u in usages),
        "output_tokens": sum(int(u.get("output_tokens") or 0) for u in usages),
        "latency_ms": sum(int(u.get("latency_ms") or 0) for u in usages),
        "error": last.get("error"),
        "cost_usd": _sum_costs(usages),
    }
    if "guard" in last:
        merged["guard"] = last["guard"]
    return merged


async def _ask_model(
    llm: LLM, *, tier: Tier, system: str, prompt: str
) -> tuple[AgentDecision | None, dict[str, Any]]:
    """Returns the decision (None on failure) and the usage record for this one call."""
    started = time.perf_counter()
    try:
        result = await llm.generate_json(
            tier=tier,
            system=system,
            prompt=prompt,
            schema=AgentDecision,
            timeout_s=LLM_TIMEOUT_S,
        )
    except LLMError as e:
        return None, {
            "model": tier,
            "input_tokens": 0,
            "output_tokens": 0,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "error": str(e),
            "cost_usd": None,
        }
    return result.value, {
        "model": result.model,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "latency_ms": result.latency_ms,
        "error": None,
        "cost_usd": result.cost_usd,
    }


def _analysis_from_decision(
    decision: AgentDecision, playbook: Playbook, candidates: list[Case], text: str
) -> Analysis:
    """Maps the model's answer onto the domain `Analysis`, guarding what reconcile relies on."""
    known_types = {c.id for c in playbook.case_types}
    case_type_id = decision.case_type_id if decision.case_type_id in known_types else None
    open_cases = [c for c in candidates if c.is_open]
    category = decision.category
    ticket_number: int | None = None
    unmatched = case_type_id is not None and not any(
        c.case_type == case_type_id for c in open_cases
    )

    if category == "resolution_signal":
        if not open_cases:
            category = "needs_human"
        elif unmatched and len(open_cases) == 1:
            # A single open case (for example an untyped one) is what the guest says is fixed.
            ticket_number = open_cases[0].number
            case_type_id = open_cases[0].case_type
        elif unmatched:
            category = "needs_human"
    elif category == "status_update":
        if not open_cases:
            category = "needs_human"
        elif unmatched and len(open_cases) == 1 and open_cases[0].case_type is None:
            ticket_number = open_cases[0].number
            case_type_id = None
        elif unmatched:
            category = "needs_human"  # a different typed problem with no open case of that type

    if category == "question" and not decision.answered:
        category = "needs_human"  # the guest was told a colleague follows up: that is a case
    if category == "noise":
        case_type_id = None

    if ticket_number is None and case_type_id is None and category in TRIAGE_CATEGORIES:
        untyped = next((c for c in open_cases if c.case_type is None), None)
        if untyped is not None:
            ticket_number = untyped.number  # keep an untyped open case instead of a duplicate

    override: PriorityOverride | None = None
    if decision.priority_override != "none" and decision.priority_override_reason.strip():
        override = PriorityOverride(
            priority=Priority(decision.priority_override),
            reason=decision.priority_override_reason.strip(),
        )

    return Analysis(
        category=category,
        case_type_id=case_type_id,
        ticket_number=ticket_number,
        summary=decision.summary.strip() or text[:200],
        priority_override=override,
    )


def _fallback_analysis(text: str, candidates: list[Case]) -> Analysis:
    """A needs-a-person triage that reuses one untyped open case instead of opening another."""
    untyped = next((c for c in candidates if c.is_open and c.case_type is None), None)
    return Analysis(
        category="needs_human",
        summary=text[:200],
        ticket_number=untyped.number if untyped else None,
    )


async def _notify_staff(
    db: AsyncSession,
    *,
    notifier: Notifier,
    kind: str,
    unit_name: str,
    reason: str,
    card: HandoffCard | None,
    conversation_id: uuid.UUID,
    ticket_id: uuid.UUID | None,
    include_managers: bool,
    now: datetime,
) -> list[PendingDelivery]:
    roles = (Role.specialist, Role.manager) if include_managers else (Role.specialist,)
    users = (
        (await db.execute(sa.select(User).where(User.role.in_(roles)).order_by(User.email)))
        .scalars()
        .all()
    )
    if not users:
        return []
    link = f"/board?ticket={ticket_id}" if ticket_id is not None else "/console"
    if kind == "emergency":
        title = f"Possible medical emergency in {unit_name}"
        body = EMERGENCY_WHAT
    else:
        title = f"Conversation needs a person · {unit_name}"
        body = card.problem if card is not None else reason
    items = [
        NotificationIn(
            user_id=u.id,
            kind=kind,
            title=title,
            body=body,
            link=link,
            ticket_id=ticket_id,
            conversation_id=conversation_id,
            email=False,
            recipient_email=u.email,
        )
        for u in users
    ]
    return await notifier.record(db, items, now=now)


async def _record_tickets(
    db: AsyncSession,
    *,
    ticket_ids: list[uuid.UUID],
    conversation_id: uuid.UUID,
    analysis: Analysis,
    decision: AgentDecision | None,
    guest_text: str,
    usages: list[dict[str, Any]],
    handoff_reason: str | None,
    handoff_card: HandoffCard | None,
    now: datetime,
) -> None:
    """Links touched cases to the conversation, sets what/why and logs model usage per ticket."""
    if not ticket_ids:
        return
    last_error = usages[-1]["error"] if usages else None
    write_state = analysis.category in TRIAGE_CATEGORIES | {"emergency"}
    if last_error is not None:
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
                **prior,
                "what": what or prior.get("what", ""),
                "why": why or prior.get("why", ""),
            }
        for usage in usages:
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
        if handoff_reason is not None and handoff_card is not None:
            db.add(
                TicketEventRow(
                    id=uuid.uuid4(),
                    ticket_id=ticket_id,
                    at=now,
                    actor=EventActor.agent,
                    kind=TicketEventKind.handoff,
                    cause=f"Handed to a colleague ({handoff_reason})",
                    data=handoff_card.model_dump(),
                )
            )
    await db.flush()
