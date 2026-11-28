import asyncio
import time
from typing import Any

from google import genai
from google.genai import types

from app.ports.llm import LLMError, LLMResult, T, Tier


class GeminiLLM:
    """`LLM` port over google-genai. Any failure (including timeout) becomes `LLMError`."""

    def __init__(self, *, api_key: str, models: dict[Tier, str], client: Any = None) -> None:
        self._client = client or genai.Client(api_key=api_key)
        self._models = models

    async def generate_json(
        self,
        *,
        tier: Tier,
        system: str,
        prompt: str,
        schema: type[T],
        timeout_s: float = 20,
    ) -> LLMResult[T]:
        model = self._models[tier]
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_schema=schema,
        )
        started = time.perf_counter()
        try:
            response = await asyncio.wait_for(
                self._client.aio.models.generate_content(
                    model=model, contents=prompt, config=config
                ),
                timeout=timeout_s,
            )
            value = response.parsed
            if not isinstance(value, schema):
                value = schema.model_validate_json(response.text or "")
        except Exception as e:  # any vendor or parsing failure is one error class for callers
            raise LLMError(f"{type(e).__name__}: {str(e)[:200]}") from e
        usage = response.usage_metadata
        return LLMResult(
            value=value,
            model=model,
            input_tokens=(usage.prompt_token_count or 0) if usage else 0,
            output_tokens=(usage.candidates_token_count or 0) if usage else 0,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
