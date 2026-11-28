from datetime import datetime

from app.adapters.db.chat_repo import KnowledgeEntry, ReservationContext
from app.adapters.db.models import Message
from app.domain.playbook import Playbook
from app.domain.tasks import Case

MAX_KNOWLEDGE_CHARS = 1500
MAX_KNOWLEDGE_ITEMS = 8

CATEGORY_GUIDE = (
    "Pick exactly one category for the latest guest message:\n"
    "- question: asks for information the knowledge covers. "
    "Answer it; no case unless a problem is also reported.\n"
    "- new_issue: reports a problem that needs someone to act. "
    "Set case_type_id to the best matching case type.\n"
    "- status_update: asks about, or adds to, an open case of this guest. "
    "Set case_type_id to that open case's type.\n"
    "- resolution_signal: says the problem is fixed or gone. "
    "Set case_type_id to the open case's type.\n"
    "- needs_human: unclear, sensitive, complaining, or anything outside the menu. "
    'Set case_type_id to "" unless a menu type clearly fits.\n'
    '- noise: small talk or thanks that needs no action. Set case_type_id to "".\n'
    "- emergency: any danger to people or property "
    "(fire, gas, flood with risk, injury, illness that may be serious).\n"
)

RULES = (
    "Rules you must follow:\n"
    "- Reply in the guest's language. Keep the reply short, warm and plain.\n"
    "- Use only the knowledge provided. If it does not answer, say a colleague "
    "will follow up. Never invent facts, times, prices or codes.\n"
    '- Never give medical advice. For any emergency use category "emergency" '
    "and tell the guest to call the emergency number.\n"
    "- Never offer cancellation, refund or compensation terms. "
    "Never mention amounts or money.\n"
    '- Never use internal words: no case numbers, team names, task names, status names or "ARB-".\n'
    "- Do not promise a time unless the knowledge gives one.\n"
)


def build_system(playbook: Playbook) -> str:
    menu = "\n".join(
        f"- {c.id}: {c.name}. {c.description} Signals: {'; '.join(c.signals)}"
        for c in playbook.case_types
    )
    guardrails = "\n".join(f"- {g}" for g in playbook.guardrails)
    return (
        "You are the guest messaging assistant of a short-term rental operator. "
        "You talk with one guest about their stay.\n\n"
        f"{CATEGORY_GUIDE}\n"
        f"Case types (use the id exactly, or \"\" when none fits):\n{menu}\n\n"
        f"{RULES}\n"
        f"House rules for every case:\n{guardrails}\n\n"
        "Also return: a one-line summary of the problem in plain words, and the case in "
        "two short sentences (what is happening, and why it matters or what it needs next). "
        "Leave summary, what and why empty for questions and noise."
    )


def _knowledge_block(entries: list[KnowledgeEntry]) -> str:
    if not entries:
        return "(none for this unit)"
    parts = []
    for entry in entries[:MAX_KNOWLEDGE_ITEMS]:
        body = entry.body.strip()[:MAX_KNOWLEDGE_CHARS]
        parts.append(f"### {entry.title}\n{body}")
    return "\n\n".join(parts)


def _cases_block(cases: list[Case]) -> str:
    open_cases = [c for c in cases if c.is_open]
    if not open_cases:
        return "(none)"
    return "\n".join(
        f"- case_type_id={c.case_type or '""'}; status={c.status.value}; "
        f"title={c.title}; problem={c.problem or '-'}"
        for c in open_cases
    )


def _history_block(messages: list[Message]) -> str:
    if not messages:
        return "(no earlier messages)"
    return "\n".join(f"{m.role.value}: {m.text}" for m in messages)


def build_prompt(
    *,
    ctx: ReservationContext,
    knowledge: list[KnowledgeEntry],
    open_cases: list[Case],
    history: list[Message],
    text: str,
    now: datetime,
) -> str:
    return (
        f"Current time: {now.isoformat()}\n"
        f"Guest first name: {ctx.guest_first_name or 'unknown'}\n"
        f"Guest language: {ctx.language}\n"
        f"Unit: {ctx.unit_name}\n\n"
        f"Open cases already raised for this stay:\n{_cases_block(open_cases)}\n\n"
        f"Knowledge for this unit:\n{_knowledge_block(knowledge)}\n\n"
        f"Conversation so far:\n{_history_block(history)}\n\n"
        f"Latest guest message:\n{text}"
    )
