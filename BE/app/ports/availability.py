import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

from app.domain.availability import UnitState
from app.domain.enums import HoldKind, HoldPlacer, HoldStatus


class HoldExists(Exception):
    """The unit already has an open hold for this case."""

    def __init__(self, hold_id: uuid.UUID) -> None:
        super().__init__(f"unit already held: {hold_id}")
        self.hold_id = hold_id


class HoldNotFound(LookupError):
    pass


class ReleaseBlocked(ValueError):
    """The hold cannot be released yet (its fix task is not done)."""


@dataclass(frozen=True)
class HoldView:
    id: uuid.UUID
    unit_id: str
    ticket_id: uuid.UUID
    task_id: uuid.UUID | None
    kind: HoldKind
    reason: str
    status: HoldStatus
    placed_by: HoldPlacer
    placed_at: datetime
    release_proposed_at: datetime | None
    released_by_user_id: uuid.UUID | None
    released_at: datetime | None
    release_note: str | None


class UnitAvailability(Protocol):
    """Unit holds and offerability. Writes flush; the caller owns the transaction."""

    async def place_hold(
        self,
        *,
        unit_id: str,
        ticket_id: uuid.UUID,
        kind: HoldKind,
        reason: str,
        placed_by: HoldPlacer,
        now: datetime,
    ) -> HoldView:
        """Raises HoldExists when the unit already has an open hold for this case."""
        ...

    async def propose_release(
        self, hold_id: uuid.UUID, *, user_id: uuid.UUID, now: datetime
    ) -> HoldView:
        """Raises HoldNotFound, or ValueError when the hold is already released."""
        ...

    async def release(
        self, hold_id: uuid.UUID, *, user_id: uuid.UUID, note: str, now: datetime
    ) -> HoldView:
        """Raises HoldNotFound, or ReleaseBlocked when the hold's fix task is not done."""
        ...

    async def list_holds(self, status: HoldStatus | None = None) -> list[HoldView]: ...

    async def unit_state(self, unit_id: str, start: date, end: date) -> UnitState: ...
