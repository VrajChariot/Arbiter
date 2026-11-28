from dataclasses import dataclass
from typing import Literal, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

Tier = Literal["lite", "fast", "strong"]


class LLMError(Exception):
    """Any model failure: transport, timeout, refusal or unparsable output."""


@dataclass(frozen=True)
class LLMResult[T: BaseModel]:
    value: T
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    cost_usd: float | None = None


class LLM(Protocol):
    async def generate_json(
        self,
        *,
        tier: Tier,
        system: str,
        prompt: str,
        schema: type[T],
        timeout_s: float = 20,
    ) -> LLMResult[T]: ...
