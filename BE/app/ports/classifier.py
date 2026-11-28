from typing import Literal, Protocol

from pydantic import BaseModel


class NoulQ(BaseModel):
    """Yes/no question. Value is a bool."""

    kind: Literal["noul"] = "noul"
    instructions: str
    true_description: str | None = None
    false_description: str | None = None


class ChoiceQ(BaseModel):
    """Pick one of `options` (key -> criteria text)."""

    kind: Literal["choice"] = "choice"
    instructions: str
    options: dict[str, str]


class ScoreQ(BaseModel):
    """Pick one ordered level."""

    kind: Literal["score"] = "score"
    instructions: str
    levels: list[str]


Q = NoulQ | ChoiceQ | ScoreQ


class Answer(BaseModel):
    value: str | bool
    probabilities: dict[str, float] = {}
    confidence: float = 0.0


class Classification(BaseModel):
    answers: dict[str, Answer]
    model: str
    latency_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    fallback: bool = False  # True when the secondary classifier answered


class Classifier(Protocol):
    async def classify(self, input: str, questions: dict[str, Q]) -> Classification: ...
