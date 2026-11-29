"""When a new request gets a follow-up question instead of a ticket.

A draft thread (no ticket yet) holds back the ticket while the guest's description is too thin to
make a good one. The model flags that with `needs_more_info` and a question; the rules below decide
whether the turn honours it. Pure functions: the use case feeds them what it already read.
"""

from collections.abc import Sequence

from app.adapters.db.models import Message
from app.agent.decision import AgentDecision
from app.agent.guard import reply_problem
from app.domain.enums import MessageRole, Priority
from app.domain.events import Analysis
from app.domain.playbook import CaseType, Playbook
from app.domain.tasks import Case

MAX_FOLLOW_UPS = 2  # the third guest message always opens the ticket with what is known
FOLLOW_UP_KIND = "follow_up"  # `llm_meta["kind"]` of an agent reply that asks a follow-up
TICKET_CATEGORIES = frozenset({"new_issue", "needs_human"})


def always_escalates(case_type: CaseType | None) -> bool:
    if case_type is None:
        return False
    return any(rule.strip().lower().startswith("always:") for rule in case_type.escalate_when)


def follow_up_rounds(history: Sequence[Message]) -> int:
    """How many follow-up questions the agent already asked in this draft thread."""
    return sum(
        1
        for m in history
        if m.role == MessageRole.agent and (m.llm_meta or {}).get("kind") == FOLLOW_UP_KIND
    )


def _urgent(decision: AgentDecision, case_type: CaseType | None) -> bool:
    if decision.priority_override == "urgent":
        return True
    return case_type is not None and case_type.default_priority is Priority.urgent


def _reuses_open_case(analysis: Analysis, candidates: Sequence[Case]) -> bool:
    """A turn that updates an open case opens no ticket, so there is nothing to wait for."""
    if analysis.ticket_number is not None:
        return True
    return any(
        c.is_open and analysis.case_type_id is not None and c.case_type == analysis.case_type_id
        for c in candidates
    )


def follow_up_question(
    *,
    decision: AgentDecision,
    analysis: Analysis,
    playbook: Playbook,
    candidates: Sequence[Case],
    history: Sequence[Message],
) -> str | None:
    """The question to ask instead of opening a ticket, or None when the turn opens it.

    Opens at once: danger to people, a guest who asks for a person, a flat that must change, an
    urgent or always-escalated case type (waiting hurts), a rule from the playbook that applies,
    and any turn after the second round of questions."""
    question = decision.follow_up_question.strip()
    if not decision.needs_more_info or not question:
        return None
    if analysis.category not in TICKET_CATEGORIES or _reuses_open_case(analysis, candidates):
        return None
    if follow_up_rounds(history) >= MAX_FOLLOW_UPS:
        return None
    if decision.asked_for_person or decision.needs_relocation or decision.escalation_applies:
        return None
    case_type = playbook.case(analysis.case_type_id) if analysis.case_type_id else None
    if _urgent(decision, case_type) or always_escalates(case_type):
        return None
    if reply_problem(question, playbook) is not None:
        return None
    return question
