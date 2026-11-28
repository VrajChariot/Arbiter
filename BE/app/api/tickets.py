import uuid

from fastapi import APIRouter, HTTPException, Request

from app.adapters.db import ticket_views
from app.auth.deps import DbDep, StaffRead
from app.domain.ticket_views import TicketDetail, TicketSummary

router = APIRouter(prefix="/api", tags=["tickets"])


@router.get("/tickets", operation_id="listTickets")
async def list_tickets(request: Request, _: StaffRead, db: DbDep) -> list[TicketSummary]:
    return await ticket_views.list_tickets(db, request.app.state.playbook.get())


@router.get("/tickets/{ticket_id}", operation_id="getTicket")
async def get_ticket(
    ticket_id: uuid.UUID, request: Request, _: StaffRead, db: DbDep
) -> TicketDetail:
    detail = await ticket_views.get_ticket(db, ticket_id, request.app.state.playbook.get())
    if detail is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return detail
