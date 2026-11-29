"""The stored post-call summary for the specialist console."""

import uuid

from fastapi import APIRouter, HTTPException

from app.adapters.db.models import Call
from app.auth.deps import DbDep, StaffRead
from app.domain.calls import CallSummary, FollowUp
from app.use_cases.call_summary import transcript_lines

router = APIRouter(prefix="/api/calls", tags=["calls"])


@router.get("/{call_id}/summary", operation_id="getCallSummary")
async def get_call_summary(call_id: uuid.UUID, me: StaffRead, db: DbDep) -> CallSummary:
    call = await db.get(Call, call_id)
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")
    return CallSummary(
        call_id=str(call.id),
        state=call.state,
        summary=call.summary,
        outcome=call.outcome,
        follow_ups=[FollowUp.model_validate(f) for f in call.follow_ups or []],
        transcript=await transcript_lines(db, call),
    )
