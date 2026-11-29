from typing import Annotated

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request

from app.adapters.db.models import Guest, Reservation, Ticket, Unit
from app.agent.texts import language_or_default
from app.auth.deps import DbDep, StaffRead, require_roles
from app.domain.auth import Role, StaffMe
from app.domain.manager import ClosureIn, ClosureOut, UnitOut, UnitReservationOut
from app.use_cases.closure import (
    ClosureHoldConflict,
    InvalidClosureDates,
    UnitNotFound,
    close_unit,
)

router = APIRouter(prefix="/api/units", tags=["units"])

ManagerMe = Annotated[StaffMe, Depends(require_roles(Role.manager))]


@router.get("", response_model=list[UnitOut], operation_id="listUnits")
async def list_units(db: DbDep, _me: StaffRead) -> list[UnitOut]:
    rows = (await db.execute(sa.select(Unit).order_by(Unit.name))).scalars().all()
    return [
        UnitOut(id=u.id, name=u.name, address=u.address, city=u.city, building=u.building)
        for u in rows
    ]


@router.get(
    "/{unit_id}/reservations",
    response_model=list[UnitReservationOut],
    operation_id="listUnitReservations",
)
async def list_unit_reservations(
    unit_id: str, db: DbDep, _me: StaffRead
) -> list[UnitReservationOut]:
    rows = (
        await db.execute(
            sa.select(Reservation, Guest)
            .join(Guest, Guest.id == Reservation.guest_id)
            .where(Reservation.unit_id == unit_id)
            .order_by(Reservation.check_in)
        )
    ).all()
    return [
        UnitReservationOut(
            reservation_id=r.id,
            guest_name=g.name,
            language=language_or_default(g.language),
            check_in=r.check_in,
            check_out=r.check_out,
            status=r.status,
        )
        for r, g in rows
    ]


@router.post(
    "/{unit_id}/closures",
    response_model=ClosureOut,
    status_code=201,
    operation_id="closeUnit",
)
async def close_unit_route(
    unit_id: str, body: ClosureIn, request: Request, db: DbDep, me: ManagerMe
) -> ClosureOut:
    app = request.app
    try:
        result = await close_unit(
            db,
            llm=app.state.llm,
            playbook=app.state.playbook.get(),
            unit_id=unit_id,
            start=body.start,
            end=body.end,
            reason=body.reason,
            manager_id=me.id,
            now=app.state.clock.now(),
        )
    except UnitNotFound as exc:
        raise HTTPException(status_code=404, detail="Unit not found") from exc
    except InvalidClosureDates as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ClosureHoldConflict as exc:
        raise HTTPException(status_code=409, detail="Unit already has an open hold") from exc

    parent = await db.get(Ticket, result.parent_ticket_id)
    assert parent is not None
    deliveries = await app.state.notifier.record(
        db, result.notifications, now=app.state.clock.now()
    )
    await db.commit()
    if deliveries:
        await app.state.notifier.deliver(deliveries)
    app.state.hub.publish("board", {"type": "ticket", "ticket_id": str(parent.id)})
    for child_id in result.child_ticket_ids:
        app.state.hub.publish("board", {"type": "ticket", "ticket_id": str(child_id)})
    return ClosureOut(
        parent_ticket_id=str(parent.id),
        parent_number=parent.number,
        hold_id=str(result.hold_id),
        child_ticket_ids=[str(c) for c in result.child_ticket_ids],
        outbound_ids=[str(o) for o in result.outbound_ids],
    )
