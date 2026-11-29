"""Voice-call intervention routes (plan 7.2 B6): staff ring and claim; the guest starts, asks for
a person, and ends a call. Every change is committed first, then published."""

import uuid

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Request, Response

from app.adapters.db import chat_repo
from app.adapters.db.models import Call, Conversation
from app.auth.deps import CurrentGuest, DbDep, StaffRead, TicketAccess
from app.domain.auth import Role, StaffMe
from app.domain.calls import ClaimCallResult, GuestCallView, RingingCall, RtcSignal, StaffCallView
from app.domain.enums import CLOSED_STATUSES, CallState
from app.use_cases import calls, copilot
from app.use_cases.calls import CallForbidden, publish_call_change
from app.use_cases.ownership import ConsoleConflict, ConsoleNotFound

router = APIRouter(tags=["calls"])


async def _guest_call(db: DbDep, call_id: uuid.UUID, reservation_id: str, *, lock: bool) -> Call:
    stmt = sa.select(Call).where(Call.id == call_id)
    if lock:
        stmt = stmt.with_for_update()
    call = (await db.execute(stmt)).scalar_one_or_none()
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")
    conversation = await db.get(Conversation, call.conversation_id)
    if conversation is None or conversation.reservation_id != reservation_id:
        raise HTTPException(status_code=404, detail="Call not found")
    return call


@router.get("/api/calls/ringing", operation_id="listRingingCalls")
async def list_ringing_calls(me: StaffRead, db: DbDep) -> list[RingingCall]:
    return await calls.ringing_for(db, me)


@router.post("/api/calls/{call_id}/claim", operation_id="claimCall")
async def claim_call(
    call_id: uuid.UUID, request: Request, me: StaffRead, db: DbDep
) -> ClaimCallResult:
    app = request.app
    try:
        change, deliveries = await calls.claim(
            db, call_id, me, app.state.clock.now(), notifier=app.state.notifier
        )
    except CallForbidden:
        raise HTTPException(status_code=403, detail="You can't take this call") from None
    except ConsoleConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except ConsoleNotFound:
        raise HTTPException(status_code=404, detail="Call not found") from None
    await db.commit()
    publish_call_change(app.state.hub, change)
    app.state.hub.publish(f"conversation:{change.conversation_id}", {"type": "owner"})
    copilot.on_utterance(app, change.conversation_id)
    if deliveries:
        await app.state.notifier.deliver(deliveries)
    return ClaimCallResult(
        ticket_id=str(change.ticket_id), conversation_id=str(change.conversation_id)
    )


@router.post("/api/calls/{call_id}/decline", operation_id="declineCall", status_code=204)
async def decline_call(call_id: uuid.UUID, request: Request, me: StaffRead, db: DbDep) -> Response:
    try:
        change = await calls.decline(db, call_id, me, request.app.state.clock.now())
    except ConsoleNotFound:
        raise HTTPException(status_code=404, detail="Call not found") from None
    await db.commit()
    if change is not None:
        publish_call_change(request.app.state.hub, change)
    return Response(status_code=204)


@router.post("/api/guest/tickets/{ticket_id}/call", operation_id="startGuestCall")
async def start_guest_call(
    ticket_id: uuid.UUID, request: Request, guest: CurrentGuest, db: DbDep
) -> GuestCallView:
    ticket = await chat_repo.ticket_in_reservation(db, ticket_id, guest.reservation_id)
    if ticket is None or ticket.conversation_id is None:
        raise HTTPException(status_code=404, detail="Request not found")
    if ticket.status in CLOSED_STATUSES:
        raise HTTPException(
            status_code=409, detail="This request is resolved. Start a new request."
        )
    _, change = await calls.start(db, conversation_id=ticket.conversation_id, ticket_id=ticket.id)
    view = await calls.guest_view(db, ticket.conversation_id)
    await db.commit()
    if change is not None:
        publish_call_change(request.app.state.hub, change)
    assert view is not None
    return view


@router.post("/api/guest/calls/{call_id}/talk-to-person", operation_id="requestGuestCallPerson")
async def request_guest_call_person(
    call_id: uuid.UUID, request: Request, guest: CurrentGuest, db: DbDep
) -> GuestCallView:
    call = await _guest_call(db, call_id, guest.reservation_id, lock=True)
    if call.state == CallState.ended:
        raise HTTPException(status_code=409, detail="This call has ended")
    change = await calls.request_person(db, call, now=request.app.state.clock.now())
    view = await calls.guest_view(db, call.conversation_id)
    await db.commit()
    if change is not None:
        publish_call_change(request.app.state.hub, change)
    assert view is not None
    return view


@router.post("/api/guest/calls/{call_id}/end", operation_id="endGuestCall", status_code=204)
async def end_guest_call(
    call_id: uuid.UUID, request: Request, guest: CurrentGuest, db: DbDep
) -> Response:
    call = await _guest_call(db, call_id, guest.reservation_id, lock=True)
    change = None if call.state == CallState.ended else await calls.end(db, call)
    await db.commit()
    if change is not None:
        publish_call_change(request.app.state.hub, change)
        calls.summarize_after_end(request.app, call_id)
    return Response(status_code=204)


@router.get("/api/tickets/{ticket_id}/call", operation_id="getTicketCall")
async def get_ticket_call(ticket: TicketAccess, db: DbDep) -> StaffCallView | None:
    if ticket.conversation_id is None:
        return None
    call = await calls.recent_call(db, ticket.conversation_id)
    return None if call is None else await calls.staff_view(db, call)


async def _claimed_call(db: DbDep, call_id: uuid.UUID, me: StaffMe) -> Call:
    call = await db.get(Call, call_id)
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")
    if call.claimed_by_user_id != me.id:
        raise HTTPException(status_code=403, detail="Only the person on this call can do that")
    return call


@router.post("/api/calls/{call_id}/rtc", operation_id="sendCallRtc", status_code=204)
async def send_call_rtc(
    call_id: uuid.UUID, body: RtcSignal, request: Request, me: StaffRead, db: DbDep
) -> Response:
    call = await _claimed_call(db, call_id, me)
    if call.state != CallState.human:
        raise HTTPException(status_code=409, detail="This call is not with a person")
    if body.kind == "answer":
        raise HTTPException(status_code=422, detail="Staff send offers, not answers")
    if calls.rtc_too_large(body):
        raise HTTPException(status_code=413, detail="Signal payload too large")
    request.app.state.hub.publish(
        f"conversation:{call.conversation_id}", calls.rtc_event(call.id, "staff", body)
    )
    return Response(status_code=204)


@router.post("/api/calls/{call_id}/end", operation_id="endCall")
async def end_call(call_id: uuid.UUID, request: Request, me: StaffRead, db: DbDep) -> StaffCallView:
    call = (
        await db.execute(sa.select(Call).where(Call.id == call_id).with_for_update())
    ).scalar_one_or_none()
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")
    if me.role is not Role.manager and call.claimed_by_user_id != me.id:
        raise HTTPException(status_code=403, detail="Only the person on this call can end it")
    if call.state == CallState.ended:
        return await calls.staff_view(db, call)
    change = await calls.end(db, call)
    await db.commit()
    await db.refresh(call)
    publish_call_change(request.app.state.hub, change)
    calls.summarize_after_end(request.app, call_id)
    return await calls.staff_view(db, call)


@router.post("/api/guest/calls/{call_id}/rtc", operation_id="sendGuestCallRtc", status_code=204)
async def send_guest_call_rtc(
    call_id: uuid.UUID, body: RtcSignal, request: Request, guest: CurrentGuest, db: DbDep
) -> Response:
    call = await _guest_call(db, call_id, guest.reservation_id, lock=False)
    if call.state != CallState.human or call.claimed_by_user_id is None:
        raise HTTPException(status_code=409, detail="This call is not with a person")
    if body.kind == "offer":
        raise HTTPException(status_code=422, detail="Guests send answers, not offers")
    if calls.rtc_too_large(body):
        raise HTTPException(status_code=413, detail="Signal payload too large")
    request.app.state.hub.publish(
        f"user:{call.claimed_by_user_id}", calls.rtc_event(call.id, "guest", body)
    )
    return Response(status_code=204)
