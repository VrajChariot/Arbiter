"""Public property-manager fix pages: `/api/fix/{token}`. Token-guarded like `api/field.py`."""

from datetime import datetime
from typing import Literal

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import TaskRow, Ticket, TicketEventRow, Unit, UnitHold
from app.auth.deps import DbDep
from app.auth.fix_links import MAX_AGE_S, FixClaims, FixLinkExpired, FixLinkInvalid, verify_fix_link
from app.domain.enums import HoldStatus, TicketEventKind
from app.use_cases.unit_fix import FixAlreadyConfirmed, confirm_unit_fix, note_fix_pending

router = APIRouter(prefix="/api/fix", tags=["fix"])

_INVALID = "This link is invalid or has expired"
_REASSIGNED = "This fix was reassigned"


class FixRequestView(BaseModel):
    unit_name: str
    address: str | None
    problem: str
    guest_ticket_number: int | None
    fix_ticket_number: int
    blocked_since: datetime
    status: Literal["blocked", "released"]
    released_at: datetime | None
    release_note: str | None
    reminders_sent: int


class FixNoteIn(BaseModel):
    note: str = Field(min_length=1, max_length=1000)


class FixOut(BaseModel):
    status: str


def _claims(token: str) -> FixClaims:
    try:
        return verify_fix_link(token, MAX_AGE_S)
    except (FixLinkInvalid, FixLinkExpired) as exc:
        raise HTTPException(status_code=401, detail=_INVALID) from exc


async def _hold_for(db: AsyncSession, claims: FixClaims) -> UnitHold:
    hold = await db.get(UnitHold, claims.hold_id)
    if hold is None:
        raise HTTPException(status_code=401, detail=_INVALID)
    task = await db.get(TaskRow, hold.task_id) if hold.task_id is not None else None
    if task is None or task.assignee_user_id != claims.user_id:
        raise HTTPException(status_code=403, detail=_REASSIGNED)
    return hold


@router.get("/{token}", operation_id="getFixRequest")
async def get_fix_request(token: str, db: DbDep) -> FixRequestView:
    claims = _claims(token)
    hold = await _hold_for(db, claims)
    fix = await db.get(Ticket, hold.ticket_id)
    unit = await db.get(Unit, hold.unit_id)
    if fix is None or unit is None:
        raise HTTPException(status_code=401, detail=_INVALID)
    parent = await db.get(Ticket, fix.parent_id) if fix.parent_id is not None else None
    reminders = (
        await db.execute(
            sa.select(sa.func.count())
            .select_from(TicketEventRow)
            .where(
                TicketEventRow.ticket_id == fix.id,
                TicketEventRow.kind == TicketEventKind.fix_reminded,
            )
        )
    ).scalar_one()
    released = hold.status == HoldStatus.released
    return FixRequestView(
        unit_name=unit.name,
        address=unit.address,
        problem=fix.problem,
        guest_ticket_number=parent.number if parent is not None else None,
        fix_ticket_number=fix.number,
        blocked_since=hold.placed_at,
        status="released" if released else "blocked",
        released_at=hold.released_at,
        release_note=hold.release_note,
        reminders_sent=reminders,
    )


@router.post("/{token}/confirm", operation_id="confirmFix")
async def confirm_fix(token: str, body: FixNoteIn, request: Request, db: DbDep) -> FixOut:
    claims = _claims(token)
    hold = await _hold_for(db, claims)
    fix_ticket_id = hold.ticket_id
    now = request.app.state.clock.now()
    try:
        items = await confirm_unit_fix(
            db, hold_id=hold.id, user_id=claims.user_id, note=body.note, now=now
        )
    except FixAlreadyConfirmed as exc:
        raise HTTPException(status_code=409, detail="This fix was already confirmed") from exc
    notifier = request.app.state.notifier
    deliveries = await notifier.record(db, items, now=now) if items else []
    await db.commit()
    if deliveries:
        await notifier.deliver(deliveries)
    request.app.state.hub.publish("board", {"type": "ticket", "ticket_id": str(fix_ticket_id)})
    return FixOut(status="confirmed")


@router.post("/{token}/not-yet", operation_id="reportFixPending")
async def report_fix_pending(token: str, body: FixNoteIn, request: Request, db: DbDep) -> FixOut:
    claims = _claims(token)
    hold = await _hold_for(db, claims)
    fix_ticket_id = hold.ticket_id
    try:
        await note_fix_pending(
            db,
            hold_id=hold.id,
            user_id=claims.user_id,
            note=body.note,
            now=request.app.state.clock.now(),
        )
    except FixAlreadyConfirmed as exc:
        raise HTTPException(status_code=409, detail="This fix was already confirmed") from exc
    await db.commit()
    request.app.state.hub.publish("board", {"type": "ticket", "ticket_id": str(fix_ticket_id)})
    return FixOut(status="pending")
