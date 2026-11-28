import uuid
from datetime import UTC, date, datetime
from typing import Annotated

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.adapters.db.models import User
from app.adapters.db.unit_availability import PostgresUnitAvailability
from app.auth.deps import DbDep, StaffRead
from app.domain.auth import Role, StaffMe
from app.domain.enums import HoldKind, HoldPlacer, HoldStatus
from app.ports.availability import HoldExists, HoldNotFound, HoldView, ReleaseBlocked
from app.ports.notifier import NotificationIn

router = APIRouter(prefix="/api", tags=["unit-holds"])

PROPERTY_TEAM = "property_management"


class UnitHoldOut(BaseModel):
    id: str
    unit_id: str
    ticket_id: str
    task_id: str | None
    kind: HoldKind
    reason: str
    status: HoldStatus
    placed_by: str
    placed_at: datetime
    release_proposed_at: datetime | None
    released_by_user_id: str | None
    released_at: datetime | None
    release_note: str | None


class PlaceHoldIn(BaseModel):
    ticket_id: uuid.UUID
    unit_id: str = Field(min_length=1)
    kind: HoldKind
    reason: str = Field(min_length=1)


class ReleaseIn(BaseModel):
    note: str


class UnitAvailabilityOut(BaseModel):
    offerable: bool
    held: bool
    reason: str | None
    since: datetime | None


def _out(v: HoldView) -> UnitHoldOut:
    return UnitHoldOut(
        id=str(v.id),
        unit_id=v.unit_id,
        ticket_id=str(v.ticket_id),
        task_id=str(v.task_id) if v.task_id else None,
        kind=v.kind,
        reason=v.reason,
        status=v.status,
        placed_by=v.placed_by.value,
        placed_at=v.placed_at,
        release_proposed_at=v.release_proposed_at,
        released_by_user_id=str(v.released_by_user_id) if v.released_by_user_id else None,
        released_at=v.released_at,
        release_note=v.release_note,
    )


def _may_release(me: StaffMe) -> bool:
    return me.role == Role.manager or me.team == PROPERTY_TEAM


@router.get("/unit-holds", operation_id="listUnitHolds", response_model=list[UnitHoldOut])
async def list_unit_holds(
    db: DbDep, _me: StaffRead, status: Annotated[HoldStatus | None, Query()] = None
) -> list[UnitHoldOut]:
    holds = await PostgresUnitAvailability(db).list_holds(status)
    return [_out(h) for h in holds]


@router.post(
    "/unit-holds", operation_id="placeUnitHold", response_model=UnitHoldOut, status_code=201
)
async def place_unit_hold(body: PlaceHoldIn, db: DbDep, me: StaffRead) -> UnitHoldOut:
    try:
        view = await PostgresUnitAvailability(db).place_hold(
            unit_id=body.unit_id,
            ticket_id=body.ticket_id,
            kind=body.kind,
            reason=body.reason,
            placed_by=HoldPlacer.human,
            now=datetime.now(UTC),
        )
    except HoldExists as exc:
        raise HTTPException(
            status_code=409, detail="The unit is already held for this case"
        ) from exc
    await db.commit()
    return _out(view)


@router.post(
    "/unit-holds/{hold_id}/propose-release",
    operation_id="proposeHoldRelease",
    response_model=UnitHoldOut,
)
async def propose_hold_release(
    hold_id: uuid.UUID, request: Request, db: DbDep, me: StaffRead
) -> UnitHoldOut:
    availability = PostgresUnitAvailability(db)
    try:
        view = await availability.propose_release(hold_id, user_id=me.id, now=datetime.now(UTC))
    except HoldNotFound as exc:
        raise HTTPException(status_code=404, detail="Hold not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    recipients = (
        (
            await db.execute(
                sa.select(User).where(
                    sa.or_(User.team == PROPERTY_TEAM, User.role == Role.manager),
                    User.id != me.id,
                )
            )
        )
        .scalars()
        .all()
    )
    notifier = getattr(request.app.state, "notifier", None)
    now = datetime.now(UTC)
    if recipients and notifier is not None:
        items = [
            NotificationIn(
                user_id=u.id,
                kind="hold_release_proposed",
                title="Unit release proposed",
                body=f"{me.name} proposes releasing unit {view.unit_id}",
                link=f"/board?ticket={view.ticket_id}",
                ticket_id=view.ticket_id,
            )
            for u in recipients
        ]
        deliveries = await notifier.record(db, items, now=now)
    else:
        deliveries = []
    await db.commit()
    if deliveries and notifier is not None:
        await notifier.deliver(deliveries)
    request.app.state.hub.publish("board", {"type": "ticket", "ticket_id": str(view.ticket_id)})
    return _out(view)


@router.post(
    "/unit-holds/{hold_id}/release",
    operation_id="releaseUnitHold",
    response_model=UnitHoldOut,
)
async def release_unit_hold(
    hold_id: uuid.UUID, body: ReleaseIn, request: Request, db: DbDep, me: StaffRead
) -> UnitHoldOut:
    if not _may_release(me):
        raise HTTPException(status_code=403, detail="Forbidden")
    note = body.note.strip()
    if not note:
        raise HTTPException(status_code=422, detail="A release note is required")
    try:
        view = await PostgresUnitAvailability(db).release(
            hold_id, user_id=me.id, note=note, now=datetime.now(UTC)
        )
    except HoldNotFound as exc:
        raise HTTPException(status_code=404, detail="Hold not found") from exc
    except ReleaseBlocked as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await db.commit()
    request.app.state.hub.publish("board", {"type": "ticket", "ticket_id": str(view.ticket_id)})
    return _out(view)


@router.get(
    "/units/{unit_id}/availability",
    operation_id="unitAvailability",
    response_model=UnitAvailabilityOut,
)
async def unit_availability(
    unit_id: str,
    db: DbDep,
    _me: StaffRead,
    start: Annotated[date, Query(alias="from")],
    end: Annotated[date, Query(alias="to")],
) -> UnitAvailabilityOut:
    if end <= start:
        raise HTTPException(status_code=422, detail="'to' must be after 'from'")
    state = await PostgresUnitAvailability(db).unit_state(unit_id, start, end)
    return UnitAvailabilityOut(
        offerable=state.offerable, held=state.held, reason=state.reason, since=state.since
    )
