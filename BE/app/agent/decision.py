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


class AgentDecision(BaseModel):
    """One guest turn as the model answers it. Every field is required; use "" for none."""

    reply: str  # what the guest reads, in the guest's language
    category: Category
    case_type_id: str  # an id from the case-type menu, or "" when no case is needed
    summary: str  # one line for the case: the guest's problem in plain words
    what: str  # the case in one sentence: what is happening
    why: str  # why it matters or what it needs next
    answered: bool  # true only when the reply fully answers the guest from the provided knowledge
