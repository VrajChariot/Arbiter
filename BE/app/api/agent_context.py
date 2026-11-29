from fastapi import APIRouter, Request

from app.auth.deps import DbDep, StaffRead, TicketAccess
from app.domain.agent_context import AgentContextIn, AgentContextView
from app.use_cases import agent_context

router = APIRouter(prefix="/api/tickets", tags=["agent-context"])


@router.get(
    "/{ticket_id}/agent-context",
    response_model=AgentContextView,
    operation_id="getAgentContext",
)
async def get_agent_context(ticket: TicketAccess, db: DbDep) -> AgentContextView:
    return await agent_context.get_agent_context(db, ticket)


@router.put(
    "/{ticket_id}/agent-context",
    response_model=AgentContextView,
    operation_id="updateAgentContext",
)
async def update_agent_context(
    ticket: TicketAccess,
    body: AgentContextIn,
    request: Request,
    me: StaffRead,
    db: DbDep,
) -> AgentContextView:
    now = request.app.state.clock.now()
    await agent_context.update_agent_context(db, ticket, body, user_id=me.id, now=now)
    await db.commit()
    request.app.state.hub.publish("board", {"type": "ticket", "ticket_id": str(ticket.id)})
    return await agent_context.get_agent_context(db, ticket)
