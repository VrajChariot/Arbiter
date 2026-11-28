import uuid
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import Job, Reservation, TaskRow, TicketEventRow, UnitHold
from app.domain.availability import HoldSpan, JobSpan, ReservationSpan, UnitState, unit_state
from app.domain.enums import (
    FINISHED_TASK_STATUSES,
    EventActor,
    HoldKind,
    HoldPlacer,
    HoldStatus,
    TaskKind,
    TaskStatus,
    TicketEventKind,
)
from app.ports.availability import HoldExists, HoldNotFound, HoldView, ReleaseBlocked


def _view(row: UnitHold) -> HoldView:
    return HoldView(
        id=row.id,
        unit_id=row.unit_id,
        ticket_id=row.ticket_id,
        task_id=row.task_id,
        kind=row.kind,
        reason=row.reason,
        status=row.status,
        placed_by=row.placed_by,
        placed_at=row.placed_at,
        release_proposed_at=row.release_proposed_at,
        released_by_user_id=row.released_by_user_id,
        released_at=row.released_at,
        release_note=row.release_note,
    )


class PostgresUnitAvailability:
    """Holds and offerability in Postgres. Flushes only; the caller commits."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def _blocking_fix_task(self, ticket_id: uuid.UUID) -> uuid.UUID | None:
        """The case's first open fix task, else its last fix task, else None."""
        rows = (
            (
                await self.db.execute(
                    select(TaskRow)
                    .where(TaskRow.ticket_id == ticket_id, TaskRow.kind == TaskKind.fix)
                    .order_by(TaskRow.seq)
                )
            )
            .scalars()
            .all()
        )
        open_rows = [r for r in rows if r.status not in FINISHED_TASK_STATUSES]
        pick = open_rows[0] if open_rows else (rows[-1] if rows else None)
        return pick.id if pick else None

    def _event(
        self,
        ticket_id: uuid.UUID,
        kind: TicketEventKind,
        *,
        actor: EventActor,
        actor_user_id: uuid.UUID | None,
        cause: str,
        now: datetime,
        data: dict,
    ) -> None:
        self.db.add(
            TicketEventRow(
                ticket_id=ticket_id,
                at=now,
                actor=actor,
                actor_user_id=actor_user_id,
                kind=kind,
                cause=cause,
                data=data,
            )
        )

    async def _load(self, hold_id: uuid.UUID) -> UnitHold:
        row = await self.db.get(UnitHold, hold_id)
        if row is None:
            raise HoldNotFound(str(hold_id))
        return row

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
        row = UnitHold(
            id=uuid.uuid4(),
            unit_id=unit_id,
            ticket_id=ticket_id,
            task_id=await self._blocking_fix_task(ticket_id),
            kind=kind,
            reason=reason,
            status=HoldStatus.active,
            placed_by=placed_by,
            placed_at=now,
        )
        try:
            async with self.db.begin_nested():
                self.db.add(row)
                await self.db.flush()
        except IntegrityError as exc:
            existing = (
                await self.db.execute(
                    select(UnitHold.id).where(
                        UnitHold.unit_id == unit_id,
                        UnitHold.ticket_id == ticket_id,
                        UnitHold.status != HoldStatus.released,
                    )
                )
            ).scalar_one()
            raise HoldExists(existing) from exc
        self._event(
            ticket_id,
            TicketEventKind.hold_placed,
            actor=EventActor(placed_by.value),
            actor_user_id=None,
            cause=reason,
            now=now,
            data={"hold_id": str(row.id), "unit_id": unit_id, "kind": kind.value},
        )
        return _view(row)

    async def propose_release(
        self, hold_id: uuid.UUID, *, user_id: uuid.UUID, now: datetime
    ) -> HoldView:
        row = await self._load(hold_id)
        if row.status == HoldStatus.released:
            raise ValueError("hold is already released")
        row.status = HoldStatus.release_proposed
        row.release_proposed_at = now
        self._event(
            row.ticket_id,
            TicketEventKind.hold_release_proposed,
            actor=EventActor.human,
            actor_user_id=user_id,
            cause="release proposed",
            now=now,
            data={"hold_id": str(row.id), "unit_id": row.unit_id},
        )
        await self.db.flush()
        return _view(row)

    async def release(
        self, hold_id: uuid.UUID, *, user_id: uuid.UUID, note: str, now: datetime
    ) -> HoldView:
        row = await self._load(hold_id)
        if row.status == HoldStatus.released:
            raise ValueError("hold is already released")
        if row.task_id is not None:
            task = await self.db.get(TaskRow, row.task_id)
            if task is not None and task.status != TaskStatus.done:
                raise ReleaseBlocked("The fix task is not done")
        row.status = HoldStatus.released
        row.released_by_user_id = user_id
        row.released_at = now
        row.release_note = note
        self._event(
            row.ticket_id,
            TicketEventKind.hold_released,
            actor=EventActor.human,
            actor_user_id=user_id,
            cause=note,
            now=now,
            data={"hold_id": str(row.id), "unit_id": row.unit_id},
        )
        await self.db.flush()
        return _view(row)

    async def list_holds(self, status: HoldStatus | None = None) -> list[HoldView]:
        stmt = select(UnitHold).order_by(UnitHold.placed_at.desc())
        if status is not None:
            stmt = stmt.where(UnitHold.status == status)
        rows = (await self.db.execute(stmt)).scalars().all()
        return [_view(r) for r in rows]

    async def unit_state(self, unit_id: str, start: date, end: date) -> UnitState:
        reservations = (
            (
                await self.db.execute(
                    select(Reservation).where(
                        Reservation.unit_id == unit_id,
                        Reservation.check_in < end,
                        Reservation.check_out > start,
                    )
                )
            )
            .scalars()
            .all()
        )
        holds = (
            (
                await self.db.execute(
                    select(UnitHold).where(
                        UnitHold.unit_id == unit_id, UnitHold.status != HoldStatus.released
                    )
                )
            )
            .scalars()
            .all()
        )
        jobs = (
            (
                await self.db.execute(
                    select(Job).where(
                        Job.unit_id == unit_id,
                        Job.scheduled_date.is_not(None),
                        Job.scheduled_date >= start,
                        Job.scheduled_date < end,
                    )
                )
            )
            .scalars()
            .all()
        )
        return unit_state(
            unit_id,
            start,
            end,
            reservations=[
                ReservationSpan(r.unit_id, r.check_in, r.check_out, r.status) for r in reservations
            ],
            holds=[HoldSpan(h.unit_id, h.status, h.placed_at) for h in holds],
            jobs=[JobSpan(j.unit_id, j.status, j.scheduled_date) for j in jobs if j.scheduled_date],
        )
