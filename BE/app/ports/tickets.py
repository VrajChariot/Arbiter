import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from app.domain.enums import CreatedBy, EventActor
from app.domain.reconcile import Command, Flag
from app.domain.tasks import Case


@dataclass
class ApplyResult:
    created: list[uuid.UUID] = field(default_factory=list)
    touched: set[uuid.UUID] = field(default_factory=set)
    flags: list[Flag] = field(default_factory=list)  # includes flags that belong to no case


class TicketStore(Protocol):
    """Where cases live. Arbio's own tool could replace the default (Postgres) adapter."""

    async def get_case(self, ticket_id: uuid.UUID) -> Case | None: ...

    async def open_cases(
        self, reservation_id: str | None = None, unit_id: str | None = None
    ) -> list[Case]: ...

    async def apply(
        self,
        commands: list[Command],
        now: datetime,
        actor: EventActor = EventActor.system,
        actor_user_id: uuid.UUID | None = None,
        created_by: CreatedBy = CreatedBy.agent,
    ) -> ApplyResult: ...
