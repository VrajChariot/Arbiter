from typing import Literal

from pydantic import BaseModel

Category = Literal[
    "question",
    "new_issue",
    "status_update",
    "resolution_signal",
    "needs_human",
    "noise",
    "emergency",
]

PriorityLevel = Literal["none", "low", "medium", "high", "urgent"]


class HandoffCard(BaseModel):
    """One-line context so the specialist taking over never re-asks the guest (plan 4.3)."""

    problem: str
    tried: str
    recommendation: str


class AgentDecision(BaseModel):
    """One guest turn as the model answers it. Defaults keep existing unit tests concise."""

    reply: str  # what the guest reads, in the guest's language
    category: Category
    case_type_id: str  # an id from the case-type menu, or "" when no case is needed
    summary: str  # one line for the case: the guest's problem in plain words
    what: str  # the case in one sentence: what is happening
    why: str  # why it matters or what it needs next
    answered: bool  # true only when the reply fully answers the guest from the provided knowledge
    confidence: float = 0.9  # 0.0 to 1.0 confidence in category and case_type_id
    guest_frustration: float = 0.0  # 0.0 (calm) to 1.0 (very frustrated)
    needs_human: bool = False  # true when playbook escalate_when matches or a person must take over
    needs_relocation: bool = False  # true when the flat must change (defect, closure)
    relocation_accepted: bool = False  # true only when the guest clearly says yes to the offer
    downgrade_accepted: bool = False  # true only when the guest clearly accepts a smaller flat
    handoff_reason: str = ""  # one-line reason when handing to a person, else ""
    tried: str = ""  # one line: what the agent checked or told the guest so far
    recommendation: str = ""  # one line: concrete next step for the colleague taking over
    priority_override: PriorityLevel = "none"  # "none" unless escalate_when or facts justify it
    priority_override_reason: str = ""  # required when priority_override is non-empty
    web_search: str = ""  # query when allow_web_search is true and web facts are needed, else ""
    title: str = ""  # 3–6 words naming the guest's request, in the guest's language, no ids
    asked_for_person: bool = False  # true when the guest asks to speak to or hear from a person
    escalation_applies: bool = False  # true when a matched case type's escalate_when rule applies
    needs_more_info: bool = False  # new request only: too thin for a good ticket, ask first
    follow_up_question: str = ""  # the one short question to ask when needs_more_info is true
