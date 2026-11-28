"""Demo-only endpoints. Every route 404s unless `DEMO_MODE=true`.

Advance and clock are manager-only; the state read is for every staff user (the FE chip)."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.adapters.clock import SimulatedClock
from app.auth.deps import StaffRead, require_roles
from app.db import SessionLocal
from app.domain.auth import Role, StaffMe
from app.use_cases.replay import Replayer, UnknownSituation, load_situation

router = APIRouter(prefix="/api/demo", tags=["demo"])

ManagerMe = Annotated[StaffMe, Depends(require_roles(Role.manager))]
BERLIN = ZoneInfo("Europe/Berlin")


@dataclass
class DemoState:
    replayers: dict[str, Replayer] = field(default_factory=dict)


class FiredOut(BaseModel):
    at: datetime
    kind: str
    by: str


class AdvanceIn(BaseModel):
    include_conditional: bool = False


class AdvanceOut(BaseModel):
    fired: FiredOut | None
    remaining: int
    lines: list[str]


class ClockIn(BaseModel):
    now: datetime


class StateOut(BaseModel):
    simulated_now: datetime | None


def _demo_state(request: Request) -> DemoState:
    state = request.app.state.demo
    if state is None:
        raise HTTPException(status_code=404)
    return state


def _simulated(request: Request) -> SimulatedClock:
    clock = request.app.state.clock
    if not isinstance(clock, SimulatedClock):
        raise HTTPException(status_code=404)
    return clock


@router.get("/state", operation_id="demoState")
def demo_state(request: Request, _me: StaffRead) -> StateOut:
    if request.app.state.demo is None:
        raise HTTPException(status_code=404)
    return StateOut(simulated_now=_simulated(request).now())


@router.post("/clock", operation_id="demoSetClock")
def set_clock(body: ClockIn, request: Request, _me: ManagerMe) -> StateOut:
    clock = _simulated(request)
    now = body.now if body.now.tzinfo else body.now.replace(tzinfo=BERLIN)
    clock.set(now)
    return StateOut(simulated_now=clock.now())


@router.post("/situations/{sid}/advance", operation_id="demoAdvance")
async def advance(sid: str, body: AdvanceIn, request: Request, _me: ManagerMe) -> AdvanceOut:
    state = _demo_state(request)
    try:
        situation = load_situation(sid)
    except UnknownSituation as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    replayer = state.replayers.get(sid)
    if replayer is None:
        app = request.app
        replayer = Replayer(
            sessions=SessionLocal,
            clock=_simulated(request),
            situation=situation,
            playbook=app.state.playbook.get(),
            llm=app.state.llm,
            classifier=app.state.classifier,
            notifier=app.state.notifier,
            hub=app.state.hub,
        )
        await replayer.bootstrap()
        state.replayers[sid] = replayer
    event = replayer.next_event(body.include_conditional)
    if event is None:
        return AdvanceOut(fired=None, remaining=0, lines=[])
    step = await replayer.fire(event)
    return AdvanceOut(
        fired=FiredOut(at=event.at, kind=event.kind, by=event.by),
        remaining=replayer.remaining(body.include_conditional),
        lines=step.lines,
    )
