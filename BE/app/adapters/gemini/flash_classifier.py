import time

from pydantic import BaseModel

from app.ports.classifier import Answer, ChoiceQ, Classification, Classifier, NoulQ, Q, ScoreQ
from app.ports.llm import LLM

SYSTEM = (
    "You classify one message for a property-management back office. Answer every question "
    "using only the listed options. Return JSON {answers: [{key, value, confidence}]}; "
    'confidence is 0..1. For yes/no questions value is "true" or "false".'
)


class _AnswerOut(BaseModel):
    key: str
    value: str
    confidence: float


class _Out(BaseModel):
    # A list, not a dict: a dict schema emits `additionalProperties`, which the Gemini
    # Developer API rejects in response_schema.
    answers: list[_AnswerOut]


def _describe(key: str, q: Q) -> str:
    if isinstance(q, NoulQ):
        return f"- {key} (yes/no): {q.instructions}"
    if isinstance(q, ChoiceQ):
        options = "; ".join(f"{k}: {v}" for k, v in q.options.items())
        return f"- {key} (one of [{', '.join(q.options)}]): {q.instructions} Options: {options}"
    if not isinstance(q, ScoreQ):
        raise TypeError(f"Unsupported question type: {type(q).__name__}")
    return f"- {key} (one of [{', '.join(q.levels)}]): {q.instructions}"


class FlashClassifier:
    """`Classifier` over the fast-tier JSON LLM. Used when the decision endpoint fails."""

    def __init__(self, llm: LLM) -> None:
        self._llm = llm

    async def classify(self, input: str, questions: dict[str, Q]) -> Classification:
        started = time.perf_counter()
        questions_text = "\n".join(_describe(k, q) for k, q in questions.items())
        prompt = f"Message:\n{input}\n\nQuestions:\n{questions_text}"
        result = await self._llm.generate_json(
            tier="fast", system=SYSTEM, prompt=prompt, schema=_Out
        )
        answers: dict[str, Answer] = {}
        by_key = {a.key: a for a in result.value.answers}
        for key, q in questions.items():
            out = by_key.get(key)
            if out is None:
                raise ValueError(f"model returned no answer for {key}")
            value: str | bool
            if isinstance(q, NoulQ):
                value = out.value.strip().lower() == "true"
            else:
                value = out.value.strip()
            answers[key] = Answer(
                value=value,
                probabilities={str(value): out.confidence},
                confidence=out.confidence,
            )
        return Classification(
            answers=answers,
            model=result.model,
            latency_ms=int((time.perf_counter() - started) * 1000),
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            cost_usd=result.cost_usd,
        )


class FallbackClassifier:
    """Primary first; any exception (including timeout) goes to the secondary.

    The returned `fallback` flag shows whether the secondary answered."""

    def __init__(self, primary: Classifier, secondary: Classifier) -> None:
        self._primary = primary
        self._secondary = secondary

    async def classify(self, input: str, questions: dict[str, Q]) -> Classification:
        try:
            return await self._primary.classify(input, questions)
        except Exception:  # noqa: BLE001 - any primary failure falls back by design
            result = await self._secondary.classify(input, questions)
            return result.model_copy(update={"fallback": True})
