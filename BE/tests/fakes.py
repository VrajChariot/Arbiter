import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import Notification
from app.ports.classifier import Classification, Q
from app.ports.llm import LLMError, LLMResult, Tier
from app.ports.notifier import NotificationIn, PendingDelivery
from app.ports.web_lookup import WebResult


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
            model=f"fake-{tier}",
            input_tokens=120,
            output_tokens=30,
            latency_ms=7,
        )


class FakeWebLookup:
    def __init__(self, results: list[WebResult] | None = None) -> None:
        self.results = results or []
        self.queries: list[tuple[str, int]] = []

    async def search(self, query: str, *, max_results: int = 5) -> list[WebResult]:
        self.queries.append((query, max_results))
        return self.results[:max_results]


class RecordingNotifier:
    """Stores Notification rows in the DB and records deliveries in memory without SMTP."""

    def __init__(self) -> None:
        self.recorded: list[PendingDelivery] = []
        self.delivered: list[PendingDelivery] = []

    async def record(
        self, db: AsyncSession, items: Sequence[NotificationIn], *, now: datetime
    ) -> list[PendingDelivery]:
        out: list[PendingDelivery] = []
        for item in items:
            nid = uuid.uuid4()
            db.add(
                Notification(
                    id=nid,
                    user_id=item.user_id,
                    ticket_id=item.ticket_id,
                    conversation_id=item.conversation_id,
                    kind=item.kind,
                    title=item.title,
                    body=item.body,
                    link=item.link,
                    created_at=now,
                )
            )
            delivery = PendingDelivery(
                id=nid,
                user_id=item.user_id,
                kind=item.kind,
                title=item.title,
                body=item.body,
                link=item.link,
                ticket_id=item.ticket_id,
                conversation_id=item.conversation_id,
                created_at=now,
                email=item.email,
                recipient_email=item.recipient_email,
            )
            out.append(delivery)
            self.recorded.append(delivery)
        if out:
            await db.flush()
        return out

    async def deliver(self, deliveries: Sequence[PendingDelivery]) -> None:
        self.delivered.extend(deliveries)



class FakeClassifier:
    """Replays scripted `Classification`s in order; the last one repeats. Records questions."""

    def __init__(self, script: list[Classification]) -> None:
        self.script = script
        self.calls: list[tuple[str, dict[str, Q]]] = []

    async def classify(self, input: str, questions: dict[str, Q]) -> Classification:
        self.calls.append((input, questions))
        if not self.script:
            raise RuntimeError("no scripted classification")
        return self.script[min(len(self.calls), len(self.script)) - 1]
