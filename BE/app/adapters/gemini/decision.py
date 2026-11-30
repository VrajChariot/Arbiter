import asyncio
import time
from typing import Any

from google import genai

from app.adapters.gemini.prices import cost_usd
from app.ports.classifier import Answer, ChoiceQ, Classification, NoulQ, Q, ScoreQ

DECISION_TIMEOUT_S = 3.0


def _question_payload(q: Q) -> dict[str, Any]:
    if isinstance(q, NoulQ):
        payload: dict[str, Any] = {"type": "noul", "instructions": q.instructions}
        criteria = {
            key: text
            for key, text in (
                ("true_description", q.true_description),
                ("false_description", q.false_description),
            )
            if text
        }
        if criteria:
            payload["criteria"] = criteria
        return payload
    if isinstance(q, ChoiceQ):
        return {"type": "choice", "criteria": q.options, "instructions": q.instructions}
    if not isinstance(q, ScoreQ):
        raise TypeError(f"Unsupported question type: {type(q).__name__}")
    criteria = {level: level for level in q.levels}
    return {"type": "choice", "criteria": criteria, "instructions": q.instructions}


class GeminiDecisionClassifier:
    """`Classifier` over Gemini's decisions endpoint. Any failure or timeout raises."""

    def __init__(self, *, api_key: str, model: str, client: Any = None) -> None:
        self._api_key = api_key
        self._model = model
        self._client = client

    def _client_or_create(self) -> Any:
        if self._client is None:
            if not self._api_key:
                raise ValueError("GEMINI_API_KEY is not set")
            self._client = genai.Client(
                api_key=self._api_key, http_options={"api_version": "v1beta"}
            )
        return self._client

    async def classify(self, input: str, questions: dict[str, Q]) -> Classification:
        client = self._client_or_create()
        started = time.perf_counter()
        response = await asyncio.wait_for(
            client.aio.decisions.create(
                input=input,
                model=f"models/{self._model}",
                questions={key: _question_payload(q) for key, q in questions.items()},
            ),
            timeout=DECISION_TIMEOUT_S,
        )
        answers: dict[str, Answer] = {}
        raw_answers = getattr(response, "answers", None) or {}
        for key, q in questions.items():
            ans = raw_answers.get(key)
            if ans is None:
                raise ValueError(f"decision API returned no answer for {key}")
            probabilities = dict(getattr(ans, "probabilities", None) or {})
            if isinstance(q, NoulQ):
                # A yes/no answer carries the probability of "yes" in `noul`.
                yes = getattr(ans, "noul", None)
                if yes is None:
                    yes = 1.0 if getattr(ans, "value", False) else 0.0
                value: str | bool = float(yes) >= 0.5
                probabilities = {"true": float(yes), "false": 1.0 - float(yes)}
            else:
                value = str(getattr(ans, "choice", ""))
            answers[key] = Answer(
                value=value,
                probabilities=probabilities,
                confidence=float(getattr(ans, "confidence", 0.0) or 0.0),
            )
        input_tokens = int(getattr(response, "input_tokens", 0) or 0)
        return Classification(
            answers=answers,
            model=self._model,
            latency_ms=int((time.perf_counter() - started) * 1000),
            input_tokens=input_tokens,
            cost_usd=cost_usd(self._model, input_tokens, 0),
        )
