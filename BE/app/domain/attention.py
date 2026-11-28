"""Attention score for the console queue (plan 6.1). Pure: no I/O, no framework imports."""

from dataclasses import dataclass

from app.domain.enums import Priority

EMERGENCY_WEIGHT = 1000
NEEDS_OWNER_WEIGHT = 500
ESCALATION_WEIGHT = 200
PRIORITY_WEIGHT: dict[Priority, int] = {
    Priority.urgent: 300,
    Priority.high: 200,
    Priority.medium: 100,
}
HIGH_PRIORITY_CHIP_FROM = 200
LOW_CONFIDENCE_BELOW = 0.6
FRUSTRATED_ABOVE = 0.6
ESCALATION_PREFIX = "Playbook"


@dataclass(frozen=True)
class AttentionFacts:
    emergency: bool
    human_owned: bool
    owner_user_id: str | None
    attention_reason: str | None
    max_open_priority: Priority | None
    confidence: float | None
    frustration: float | None
    has_open_ticket: bool


@dataclass(frozen=True)
class Attention:
    score: int
    chips: list[str]


def in_queue(facts: AttentionFacts) -> bool:
    return bool(facts.attention_reason) or facts.human_owned or facts.has_open_ticket


def score_attention(facts: AttentionFacts) -> Attention:
    score = 0
    chips: list[str] = []

    if facts.emergency:
        score += EMERGENCY_WEIGHT
        chips.append("emergency")
    if facts.human_owned and facts.owner_user_id is None:
        score += NEEDS_OWNER_WEIGHT
        chips.append("needs owner")
    if facts.max_open_priority is not None:
        weight = PRIORITY_WEIGHT.get(facts.max_open_priority, 0)
        score += weight
        if weight >= HIGH_PRIORITY_CHIP_FROM:
            chips.append("high priority")
    if facts.attention_reason and facts.attention_reason.startswith(ESCALATION_PREFIX):
        score += ESCALATION_WEIGHT
        chips.append("escalation rule")
    if facts.confidence is not None:
        score += round((1 - facts.confidence) * 100)
        if facts.confidence < LOW_CONFIDENCE_BELOW:
            chips.append("low confidence")
    if facts.frustration is not None:
        score += round(facts.frustration * 100)
        if facts.frustration > FRUSTRATED_ABOVE:
            chips.append("frustrated")
    return Attention(score=score, chips=chips)
