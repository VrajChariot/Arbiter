import uuid
from datetime import UTC, date, datetime
from typing import Annotated

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.adapters.db.models import Ticket, UnitHold, User
from app.adapters.db.ticket_store import PostgresTicketStore
from app.adapters.db.unit_availability import PostgresUnitAvailability
from app.auth.deps import DbDep, StaffRead, _ticket_for_staff
from app.domain.auth import Role, StaffMe
from app.domain.enums import CreatedBy, EventActor, HoldKind, HoldPlacer, HoldStatus
from app.domain.tasks import Case
from app.ports.availability import HoldExists, HoldNotFound, HoldView, ReleaseBlocked
from app.ports.notifier import NotificationIn
from app.use_cases.unit_fix import (
    DEFAULT_FIX_HOURS,
    FIX_CASE_TYPE,
    FixAlreadyConfirmed,
    UnitFixOutcome,
    block_unit,
    confirm_unit_fix,
    open_unit_fix,
    property_manager_for_unit,
)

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


async def _block_apartment_ticket(
    db: DbDep, source: Case, body: PlaceHoldIn, me: StaffMe, now: datetime, request: Request
) -> UnitFixOutcome:
    already = await db.scalar(
        sa.select(UnitHold.id).where(
            UnitHold.ticket_id == source.id, UnitHold.status != HoldStatus.released
        )
    )
    if already is not None:
        return UnitFixOutcome(fix_ticket_id=source.id, hold_id=already, created=False)
    fix_row = await db.get(Ticket, source.id)
    parent = (
        await db.get(Ticket, fix_row.parent_id)
        if fix_row is not None and fix_row.parent_id
        else None
    )
    parent_type = (
        request.app.state.playbook.get().case(parent.case_type)
        if parent is not None and parent.case_type
        else None
    )
    hours = (parent_type.hold.max_age_hours if parent_type else None) or DEFAULT_FIX_HOURS
    return await block_unit(
        db,
        fix_id=source.id,
        source_number=parent.number if parent is not None else None,
        problem=source.problem or source.title,
        reason=body.reason or source.title,
        unit_id=body.unit_id,
        kind=body.kind,
        placed_by=HoldPlacer.human,
        now=now,
        pm=await property_manager_for_unit(db, body.unit_id),
        hours=hours,
        placed_by_user_id=me.id,
    )


@router.post(
    "/unit-holds", operation_id="placeUnitHold", response_model=UnitHoldOut, status_code=201
)
async def place_unit_hold(
    body: PlaceHoldIn, request: Request, db: DbDep, me: StaffRead
) -> UnitHoldOut:
    await _ticket_for_staff(body.ticket_id, me, db)
    now = datetime.now(UTC)
    if body.kind == HoldKind.closure:
        try:
            view = await PostgresUnitAvailability(db).place_hold(
                unit_id=body.unit_id,
                ticket_id=body.ticket_id,
                kind=body.kind,
                reason=body.reason,
                placed_by=HoldPlacer.human,
                now=now,
            )
        except HoldExists as exc:
            raise HTTPException(
                status_code=409, detail="The unit is already held for this case"
            ) from exc
        await db.commit()
        return _out(view)
    source = await PostgresTicketStore(db).get_case(body.ticket_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    if source.case_type == FIX_CASE_TYPE:
        # The apartment ticket itself: block its unit and ask the property manager.
        fix = await _block_apartment_ticket(db, source, body, me, now, request)
    else:
        fix = await open_unit_fix(
            db,
            source=source,
            unit_id=body.unit_id,
            kind=body.kind,
            placed_by=HoldPlacer.human,
            placed_by_user_id=me.id,
            playbook=request.app.state.playbook.get(),
            now=now,
        )
    if not fix.created:
        raise HTTPException(status_code=409, detail="The unit is already held for this case")
    if fix.flags:
        await PostgresTicketStore(db).apply(
            list(fix.flags), now, actor=EventActor.human, created_by=CreatedBy.human
        )
    deliveries = (
        await request.app.state.notifier.record(db, fix.notifications, now=now)
        if fix.notifications
        else []
    )
    await db.commit()
    if deliveries:
        await request.app.state.notifier.deliver(deliveries)
    request.app.state.hub.publish("board", {"type": "ticket", "ticket_id": str(fix.fix_ticket_id)})
    view = next(h for h in await PostgresUnitAvailability(db).list_holds() if h.id == fix.hold_id)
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
                link=f"/tickets/{view.ticket_id}",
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
    row = await db.get(UnitHold, hold_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Hold not found")
    holder = await db.get(Ticket, row.ticket_id)
    is_fix = holder is not None and holder.case_type == FIX_CASE_TYPE
    # The property manager or a manager confirms a fix; so may the guest's own support contact.
    own_fix = is_fix and holder is not None and holder.guest_owner_user_id == me.id
    if not (_may_release(me) or own_fix):
        raise HTTPException(status_code=403, detail="Forbidden")
    note = body.note.strip()
    if not note:
        raise HTTPException(status_code=422, detail="A release note is required")
    if is_fix:
        now = request.app.state.clock.now()
        try:
            items = await confirm_unit_fix(db, hold_id=hold_id, user_id=me.id, note=note, now=now)
        except FixAlreadyConfirmed as exc:
            raise HTTPException(status_code=409, detail="This fix was already confirmed") from exc
        notifier = request.app.state.notifier
        deliveries = await notifier.record(db, items, now=now) if items else []
        await db.commit()
        if deliveries:
            await notifier.deliver(deliveries)
        request.app.state.hub.publish("board", {"type": "ticket", "ticket_id": str(row.ticket_id)})
        view = next(h for h in await PostgresUnitAvailability(db).list_holds() if h.id == hold_id)
        return _out(view)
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
