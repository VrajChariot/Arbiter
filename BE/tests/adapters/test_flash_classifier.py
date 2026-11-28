import json
from typing import Any

import pytest

from app.adapters.gemini.flash_classifier import FlashClassifier, _AnswerOut, _Out
from app.ports.classifier import ChoiceQ, Q
from app.ports.llm import LLMResult, Tier


class FakeLLM:
    def __init__(self, value: Any) -> None:
        self._value = value
        self.schemas: list[object] = []

    async def generate_json(
        self,
        *,
        tier: Tier,
        system: str,
        prompt: str,
        schema: Any,
        timeout_s: float = 20,
    ) -> LLMResult[Any]:
        self.schemas.append(schema)
        return LLMResult(
            value=self._value,
            model="fake",
            input_tokens=10,
            output_tokens=5,
            latency_ms=1,
            cost_usd=0.001,
        )


QUESTIONS: dict[str, Q] = {
    "category": ChoiceQ(
        instructions="Pick the category.",
        options={"house_info": "Questions about the flat.", "other": "Anything else."},
    ),
    "urgency": ChoiceQ(
        instructions="How urgent is it.",
        options={"low": "Can wait.", "high": "Needs action now."},
    ),
}


def test_flash_schema_has_no_additional_properties() -> None:
    # The Gemini Developer API rejects `additionalProperties` in response_schema.
    assert "additionalProperties" not in json.dumps(_Out.model_json_schema())


async def test_flash_classifier_maps_answers_by_key() -> None:
    out = _Out(
        answers=[
            _AnswerOut(key="urgency", value="low", confidence=0.7),
            _AnswerOut(key="category", value="house_info", confidence=0.9),
        ]
    )
    llm = FakeLLM(out)

    result = await FlashClassifier(llm).classify("Where are the bins?", QUESTIONS)

    assert result.answers["category"].value == "house_info"
    assert result.answers["category"].confidence == 0.9
    assert result.answers["urgency"].value == "low"
    assert result.cost_usd == 0.001
    assert llm.schemas == [_Out]


async def test_flash_classifier_rejects_missing_answer() -> None:
    llm = FakeLLM(_Out(answers=[_AnswerOut(key="urgency", value="low", confidence=0.7)]))

    with pytest.raises(ValueError, match="no answer for category"):
        await FlashClassifier(llm).classify("Where are the bins?", QUESTIONS)
