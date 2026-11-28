import uuid
from typing import Annotated

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import Guest, OutboundMessage, Reservation, Ticket, Unit
from app.agent.texts import language_or_default
from app.auth.deps import DbDep, StaffRead, require_roles
from app.domain.auth import Role, StaffMe
from app.domain.chat import ChatMessage
from app.domain.enums import OutboundStatus
from app.domain.manager import ApproveIn, OutboundOut
from app.use_cases.closure import (
    GuestTextRefused,
    OutboundDecided,
    OutboundNotFound,
    approve_outbound,
    reject_outbound,
)

router = APIRouter(prefix="/api/outbound", tags=["outbound"])

ManagerMe = Annotated[StaffMe, Depends(require_roles(Role.manager))]


async def _out(db: AsyncSession, row: OutboundMessage) -> OutboundOut:
    ticket = await db.get(Ticket, row.ticket_id)
    reservation = await db.get(Reservation, row.reservation_id)
    assert ticket is not None and reservation is not None
    guest = await db.get(Guest, reservation.guest_id)
    unit = await db.get(Unit, reservation.unit_id)
    assert guest is not None and unit is not None
    return OutboundOut(
        id=str(row.id),
        ticket_id=str(row.ticket_id),
        ticket_number=ticket.number,
        reservation_id=row.reservation_id,
        guest_name=guest.name,
        unit_name=unit.name,
        language=language_or_default(guest.language),
        text=row.text,
        status=row.status,
        created_at=row.created_at,
        decided_at=row.decided_at,
    )


@router.get("", response_model=list[OutboundOut], operation_id="listOutbound")
async def list_outbound(
    db: DbDep,
    _me: StaffRead,
    status: Annotated[OutboundStatus | None, Query()] = None,
) -> list[OutboundOut]:
    stmt = sa.select(OutboundMessage).order_by(OutboundMessage.created_at, OutboundMessage.id)
    if status is not None:
        stmt = stmt.where(OutboundMessage.status == status)
    rows = (await db.execute(stmt)).scalars().all()
    return [await _out(db, r) for r in rows]


@router.post(
    "/{outbound_id}/approve",
    response_model=OutboundOut,
    operation_id="approveOutbound",
)
async def approve(
    outbound_id: uuid.UUID,
    request: Request,
    db: DbDep,
    me: ManagerMe,
    body: ApproveIn | None = None,
) -> OutboundOut:
    app = request.app
    try:
        row, message = await approve_outbound(
            db,
            outbound_id=outbound_id,
            playbook=app.state.playbook.get(),
            person_id=me.id,
            now=app.state.clock.now(),
            edited_text=body.text if body is not None else None,
        )
    except OutboundNotFound as exc:
        raise HTTPException(status_code=404, detail="Draft not found") from exc
    except OutboundDecided as exc:
        raise HTTPException(status_code=409, detail="Draft already decided") from exc
    except GuestTextRefused as exc:
        raise HTTPException(status_code=422, detail=f"Text cannot be sent: {exc}") from exc

    chat = ChatMessage(id=str(message.id), role=message.role, text=message.text, at=message.at)
    app.state.hub.publish(
        f"conversation:{message.conversation_id}",
        {"type": "message", "message": chat.model_dump(mode="json")},
    )
    app.state.hub.publish("board", {"type": "ticket", "ticket_id": str(row.ticket_id)})
    return await _out(db, row)


@router.post(
    "/{outbound_id}/reject",
    response_model=OutboundOut,
    operation_id="rejectOutbound",
)
async def reject(outbound_id: uuid.UUID, request: Request, db: DbDep, me: ManagerMe) -> OutboundOut:
    app = request.app
    try:
        row = await reject_outbound(
            db, outbound_id=outbound_id, person_id=me.id, now=app.state.clock.now()
        )
    except OutboundNotFound as exc:
        raise HTTPException(status_code=404, detail="Draft not found") from exc
    except OutboundDecided as exc:
        raise HTTPException(status_code=409, detail="Draft already decided") from exc
    app.state.hub.publish("board", {"type": "ticket", "ticket_id": str(row.ticket_id)})
    return await _out(db, row)
