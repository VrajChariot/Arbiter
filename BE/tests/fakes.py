from typing import Any

from pydantic import BaseModel

from app.ports.llm import LLMError, LLMResult, Tier


class FakeLLM:
    """Replays scripted outcomes: a dict is validated against the schema, an exception is raised.
    The last outcome repeats once the script runs out."""

    def __init__(self, outcomes: list[dict[str, Any] | Exception] | None = None) -> None:
        self.outcomes = outcomes or []
        self.calls: list[dict[str, Any]] = []

    async def generate_json[T: BaseModel](
        self,
        *,
        tier: Tier,
        system: str,
        prompt: str,
        schema: type[T],
        timeout_s: float = 20,
    ) -> LLMResult[T]:
        self.calls.append({"tier": tier, "system": system, "prompt": prompt})
        if not self.outcomes:
            raise LLMError("no scripted outcome")
        outcome = self.outcomes[min(len(self.calls), len(self.outcomes)) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return LLMResult(
            value=schema.model_validate(outcome),
            model="fake-fast",
            input_tokens=120,
            output_tokens=30,
            latency_ms=7,
        )
