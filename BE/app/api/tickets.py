import uuid

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db import ticket_views
from app.adapters.db.models import Ticket
from app.adapters.db.ticket_store import PostgresTicketStore
from app.auth.deps import DbDep, StaffRead
from app.domain.enums import EventActor, Priority, TicketStatus
from app.domain.reconcile import SetPriority
from app.domain.tasks import lead_task
from app.domain.ticket_views import TicketDetail, TicketSummary
from app.use_cases.field import (
    FieldReplyIn,
    apply_field_reply,
    assign_lead_task,
    assignment_items,
)
from app.use_cases.resolution import (
    Outcome,
    TicketConflict,
    confirm_close,
    publish_outcome,
    reject_close,
    set_ticket_status,
)

router = APIRouter(prefix="/api", tags=["tickets"])


@router.get("/tickets", operation_id="listTickets")
async def list_tickets(request: Request, _: StaffRead, db: DbDep) -> list[TicketSummary]:
    return await ticket_views.list_tickets(
        db, request.app.state.playbook.get(), now=request.app.state.clock.now()
    )


@router.get("/tickets/{ticket_id}", operation_id="getTicket")
async def get_ticket(
    ticket_id: uuid.UUID, request: Request, _: StaffRead, db: DbDep
) -> TicketDetail:
    detail = await ticket_views.get_ticket(
        db, ticket_id, request.app.state.playbook.get(), now=request.app.state.clock.now()
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return detail


class TicketPatchIn(BaseModel):
    status: TicketStatus | None = None
    assignee_user_id: uuid.UUID | None = None
    priority: Priority | None = None
    priority_reason: str | None = None
    resolution_note: str | None = None


class ConfirmCloseIn(BaseModel):
    resolution_note: str = Field(min_length=1)


class RejectCloseIn(BaseModel):
    reason: str = Field(min_length=1)


async def _detail_or_404(db: DbDep, request: Request, ticket_id: uuid.UUID) -> TicketDetail:
    detail = await ticket_views.get_ticket(
        db, ticket_id, request.app.state.playbook.get(), now=request.app.state.clock.now()
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return detail


async def _finish(
    request: Request,
    db: AsyncSession,
    ticket_id: uuid.UUID,
    deliveries: list,
    out: Outcome | None = None,
) -> None:
    await db.commit()
    if deliveries:
        await request.app.state.notifier.deliver(deliveries)
    if out is not None:
        publish_outcome(request.app.state.hub, out)
    request.app.state.hub.publish("board", {"type": "ticket", "ticket_id": str(ticket_id)})


def _conflict(exc: TicketConflict) -> HTTPException:
    return HTTPException(status_code=409, detail=str(exc))


@router.patch("/tickets/{ticket_id}", operation_id="updateTicket")
async def update_ticket(
    ticket_id: uuid.UUID, body: TicketPatchIn, request: Request, me: StaffRead, db: DbDep
) -> TicketDetail:
    now = request.app.state.clock.now()
    playbook = request.app.state.playbook.get()
    ticket = await db.get(Ticket, ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    deliveries: list = []
    try:
        if body.priority is not None:
            reason = (body.priority_reason or "").strip()
            if not reason:
                raise HTTPException(status_code=422, detail="A priority reason is required")
            await PostgresTicketStore(db).apply(
                [
                    SetPriority(
                        ticket_id=ticket_id,
                        priority=body.priority,
                        response_minutes=playbook.response_minutes,
                        reason=reason,
                    )
                ],
                now,
                actor=EventActor.human,
                actor_user_id=me.id,
            )
        if body.assignee_user_id is not None:
            task_ids = await assign_lead_task(
                db, ticket_id, body.assignee_user_id, now=now, actor_user_id=me.id
            )
            deliveries += await request.app.state.notifier.record(
                db, await assignment_items(db, task_ids), now=now
            )
        if body.status is not None:
            if body.status in (TicketStatus.close_proposed, TicketStatus.resolved_by_agent):
                raise HTTPException(status_code=422, detail="Use the close endpoints")
            await set_ticket_status(
                db,
                ticket_id,
                status=body.status,
                note=body.resolution_note,
                now=now,
                actor=EventActor.human,
                user_id=me.id,
            )
    except TicketConflict as exc:
        raise _conflict(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await _finish(request, db, ticket_id, deliveries)
    return await _detail_or_404(db, request, ticket_id)


@router.post("/tickets/{ticket_id}/confirm-close", operation_id="confirmTicketClose")
async def confirm_ticket_close(
    ticket_id: uuid.UUID, body: ConfirmCloseIn, request: Request, me: StaffRead, db: DbDep
) -> TicketDetail:
    now = request.app.state.clock.now()
    try:
        await confirm_close(db, ticket_id, note=body.resolution_note, now=now, user_id=me.id)
    except TicketConflict as exc:
        raise _conflict(exc) from exc
    await _finish(request, db, ticket_id, [])
    return await _detail_or_404(db, request, ticket_id)


@router.post("/tickets/{ticket_id}/reject-close", operation_id="rejectTicketClose")
async def reject_ticket_close(
    ticket_id: uuid.UUID, body: RejectCloseIn, request: Request, me: StaffRead, db: DbDep
) -> TicketDetail:
    now = request.app.state.clock.now()
    try:
        await reject_close(db, ticket_id, reason=body.reason, now=now, user_id=me.id)
    except TicketConflict as exc:
        raise _conflict(exc) from exc
    await _finish(request, db, ticket_id, [])
    return await _detail_or_404(db, request, ticket_id)


@router.post("/tickets/{ticket_id}/field-reply", operation_id="simulateFieldReply")
async def simulate_field_reply(
    ticket_id: uuid.UUID, body: FieldReplyIn, request: Request, me: StaffRead, db: DbDep
) -> TicketDetail:
    """Staff record a technician's reply on the lead task, as if sent from the field link."""
    now = request.app.state.clock.now()
    case = await PostgresTicketStore(db).get_case(ticket_id)
    if case is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    lead = lead_task(case)
    if lead is None:
        raise HTTPException(status_code=409, detail="No open task to reply on")
    try:
        result = await apply_field_reply(
            db,
            ticket_id=ticket_id,
            task_id=lead.id,
            actor_name=me.name,
            actor_user_id=me.id,
            kind=body.kind,
            note=body.note,
            llm=request.app.state.llm,
            classifier=request.app.state.classifier,
            clock=request.app.state.clock,
            playbook=request.app.state.playbook.get(),
            notifier=request.app.state.notifier,
            now=now,
        )
    except TicketConflict as exc:
        raise _conflict(exc) from exc
    await _finish(request, db, ticket_id, result.outcome.deliveries, result.outcome)
    return await _detail_or_404(db, request, ticket_id)
