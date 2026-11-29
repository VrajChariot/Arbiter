"""Copilot of the specialist who owns a ticket's conversation, chat or voice.

The state is private: the human owner reads and acts, a manager may read. A widget action runs
only for an action the server allowlist produced; what was done is stored as a ticket event.
"""

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import Conversation, Ticket, User
from app.adapters.db.ticket_store import PostgresTicketStore
from app.auth.deps import DbDep, StaffRead, TicketAccess
from app.domain.auth import Role, StaffMe
from app.domain.calls import CopilotState, ResolveWidgetBody
from app.domain.enums import CLOSED_STATUSES, CreatedBy, EventActor, TaskKind
from app.domain.reconcile import AddTask
from app.domain.tasks import TaskSpec
from app.ports.notifier import NotificationIn, PendingDelivery
from app.use_cases import copilot

router = APIRouter(prefix="/api/tickets", tags=["copilot"])


class CopilotActionResult(BaseModel):
    result: str


async def _conversation(db: AsyncSession, ticket: Ticket) -> Conversation:
    conversation = (
        await db.get(Conversation, ticket.conversation_id) if ticket.conversation_id else None
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="This ticket has no guest conversation")
    return conversation


def _require_owner(conversation: Conversation, me: StaffMe) -> None:
    if not copilot.is_human_owned(conversation):
        raise HTTPException(status_code=409, detail="This conversation is not with a specialist")
    if conversation.owner_user_id != me.id:
        raise HTTPException(status_code=403, detail="Only the specialist on this chat can act")


async def _state(
    request: Request, db: AsyncSession, ticket: Ticket, conversation: Conversation
) -> CopilotState:
    widgets = (
        copilot.current_widgets(request.app, conversation.id)
        if copilot.is_human_owned(conversation)
        else []
    )
    return CopilotState(widgets=widgets, applied=await copilot.applied_for(db, ticket.id))


async def _publish(request: Request, db: AsyncSession, conversation: Conversation) -> None:
    call = await copilot.live_human_call(db, conversation.id)
    copilot.publish(request.app, conversation.id, call.id if call is not None else None)


@router.get("/{ticket_id}/copilot", operation_id="getTicketCopilot")
async def get_ticket_copilot(
    ticket: TicketAccess, request: Request, me: StaffRead, db: DbDep
) -> CopilotState:
    conversation = await _conversation(db, ticket)
    if (
        me.role != Role.manager
        and copilot.is_human_owned(conversation)
        and conversation.owner_user_id != me.id
    ):
        raise HTTPException(status_code=403, detail="Only the specialist on this chat can see this")
    return await _state(request, db, ticket, conversation)


@router.post(
    "/{ticket_id}/copilot/widgets/{widget_id}/resolve", operation_id="resolveCopilotWidget"
)
async def resolve_copilot_widget(
    widget_id: str,
    body: ResolveWidgetBody,
    ticket: TicketAccess,
    request: Request,
    me: StaffRead,
    db: DbDep,
) -> CopilotState:
    conversation = await _conversation(db, ticket)
    _require_owner(conversation, me)
    widget = copilot.remove_widget(request.app, conversation.id, widget_id)
    if widget is None:
        raise HTTPException(status_code=404, detail="Widget not found")
    if body.outcome != "dismissed":
        copilot.record_applied(
            db,
            ticket.id,
            me,
            request.app.state.clock.now(),
            widget,
            body.outcome,
            label=widget.title,
            result=widget.body,
        )
        await db.commit()
    await _publish(request, db, conversation)
    return await _state(request, db, ticket, conversation)


@router.post("/{ticket_id}/copilot/actions/{widget_id}", operation_id="runTicketCopilotAction")
async def run_ticket_copilot_action(
    widget_id: str, ticket: TicketAccess, request: Request, me: StaffRead, db: DbDep
) -> CopilotActionResult:
    conversation = await _conversation(db, ticket)
    _require_owner(conversation, me)
    if ticket.status in CLOSED_STATUSES:
        raise HTTPException(status_code=409, detail="This ticket is resolved")
    widget = next(
        (w for w in copilot.current_widgets(request.app, conversation.id) if w.id == widget_id),
        None,
    )
    if widget is None or widget.action is None:
        raise HTTPException(status_code=404, detail="Widget not found")
    action = widget.action

    now = request.app.state.clock.now()
    deliveries: list[PendingDelivery] = []
    if action.id == "ping_team":
        user_ids = (
            (await db.execute(sa.select(User.id).where(User.team == action.team))).scalars().all()
        )
        items = [
            NotificationIn(
                user_id=user_id,
                kind="call_follow_up",
                title=f"Ping from the copilot on {ticket.title}",
                body=widget.body,
                link=f"/tickets/{ticket.id}",
                ticket_id=ticket.id,
                conversation_id=conversation.id,
            )
            for user_id in user_ids
        ]
        deliveries = await request.app.state.notifier.record(db, items, now=now)
        result = f"Pinged {len(items)} {action.team} staff"
    else:
        await PostgresTicketStore(db).apply(
            [
                AddTask(
                    ticket_id=ticket.id,
                    spec=TaskSpec(
                        team=action.team,
                        kind=TaskKind.info,
                        title=action.title or widget.title,
                        blocks_closure=False,
                        priority=ticket.priority,
                    ),
                    cause=f"Applied from copilot: {widget.title}",
                )
            ],
            now,
            actor=EventActor.human,
            actor_user_id=me.id,
            created_by=CreatedBy.human,
        )
        result = f"Created a task for {action.team}"
    copilot.record_applied(
        db, ticket.id, me, now, widget, "applied", label=action.label, result=result
    )
    await db.commit()
    copilot.remove_widget(request.app, conversation.id, widget.id)
    await _publish(request, db, conversation)
    if deliveries:
        await request.app.state.notifier.deliver(deliveries)
    return CopilotActionResult(result=result)
