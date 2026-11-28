from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import TaskRow, User
from app.auth.deps import DbDep
from app.auth.field_links import (
    MAX_AGE_S,
    FieldClaims,
    FieldLinkExpired,
    FieldLinkInvalid,
    verify_field_link,
)
from app.use_cases.field import (
    FieldReplyIn,
    FieldTaskView,
    apply_field_reply,
    field_task_view,
    my_task,
)
from app.use_cases.resolution import TicketConflict, publish_outcome

router = APIRouter(prefix="/api/field", tags=["field"])

_INVALID = "This task link is invalid or has expired"


class FieldReplyOut(BaseModel):
    status: str
    ticket_number: int


def _claims(token: str) -> FieldClaims:
    try:
        return verify_field_link(token, MAX_AGE_S)
    except (FieldLinkInvalid, FieldLinkExpired) as exc:
        raise HTTPException(status_code=401, detail=_INVALID) from exc


async def _task_for(db: AsyncSession, claims: FieldClaims) -> TaskRow:
    task = await my_task(db, claims.ticket_id, claims.user_id)
    if task is None:
        raise HTTPException(status_code=403, detail="This task was reassigned")
    return task


@router.get("/tasks/{token}", operation_id="getFieldTask")
async def get_field_task(token: str, db: DbDep) -> FieldTaskView:
    claims = _claims(token)
    task = await _task_for(db, claims)
    try:
        return await field_task_view(db, claims.ticket_id, task)
    except TicketConflict as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/tasks/{token}/reply", operation_id="replyFieldTask")
async def reply_field_task(
    token: str, body: FieldReplyIn, request: Request, db: DbDep
) -> FieldReplyOut:
    claims = _claims(token)
    task = await _task_for(db, claims)
    user = await db.get(User, claims.user_id)
    if user is None:
        raise HTTPException(status_code=403, detail="This task was reassigned")
    now = request.app.state.clock.now()
    try:
        result = await apply_field_reply(
            db,
            ticket_id=claims.ticket_id,
            task_id=task.id,
            actor_name=user.name,
            actor_user_id=user.id,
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
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await db.commit()
    if result.outcome.deliveries:
        await request.app.state.notifier.deliver(result.outcome.deliveries)
    publish_outcome(request.app.state.hub, result.outcome)
    request.app.state.hub.publish("board", {"type": "ticket", "ticket_id": str(claims.ticket_id)})
    return FieldReplyOut(status=result.status.value, ticket_number=result.ticket_number)
