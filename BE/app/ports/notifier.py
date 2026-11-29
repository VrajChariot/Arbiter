import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class NotificationIn:
    user_id: uuid.UUID
    kind: str
    title: str
    body: str
    link: str | None = None
    ticket_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    email: bool = False
    recipient_email: str | None = None


@dataclass(frozen=True)
class PendingDelivery:
    id: uuid.UUID
    user_id: uuid.UUID
    kind: str
    title: str
    body: str
    link: str | None
    ticket_id: uuid.UUID | None
    conversation_id: uuid.UUID | None
    created_at: datetime
    email: bool
    recipient_email: str | None
    tags: tuple[str, ...] = ()  # mail tags (Mailpit X-Tags): recipient role, team, kind


class NotificationView(BaseModel):
    id: str
    kind: str
    title: str
    body: str
    link: str | None
    ticket_id: str | None
    conversation_id: str | None
    created_at: datetime
    read_at: datetime | None


class Notifier(Protocol):
    async def record(
        self, db: AsyncSession, items: Sequence[NotificationIn], *, now: datetime
    ) -> list[PendingDelivery]: ...

    async def deliver(self, deliveries: Sequence[PendingDelivery]) -> None: ...
