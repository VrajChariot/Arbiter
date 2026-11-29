import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy import func, select

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.arbio_people import staff_from_people
from app.adapters.clock import SimulatedClock
from app.adapters.db.models import Message, TaskRow, Ticket, TicketEventRow, UnitHold
from app.auth.passwords import hash_password
from app.cli import apply_staff
from app.domain.enums import MessageRole, TaskKind, TaskStatus, TicketEventKind
from app.ports.classifier import Answer, Classification
from app.ports.llm import LLMResult, Tier
from app.realtime.hub import Hub
from app.runtime.scheduler import GuestUpdate
from app.use_cases.ingest_event import PartnerNote
from app.use_cases.replay import BERLIN, Replayer, load_situation, snapshot_at
from tests.fakes import FakeClassifier, RecordingNotifier

DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "arbio"
SNAPSHOT = snapshot_at(DATA_DIR)
S01_UNIT = "unt-a80ad179fd0b"
HEATING = "no_heating_hot_water"
INCLUDE = frozenset({"16:45"})
HEAT_TEXT = "We are checking the heating with a technician and will update you."
SOON_TEXT = "We are looking for a hotel and will come back to you soon."  # wait without a time
MOVE_TEXT = "We are checking whether another apartment can be offered."
# Guest-facing money: amounts and currency never appear in a reply written by Arbiter.
MONEY = re.compile(r"€|\bEUR\b|\$|\b\d+([.,]\d+)?\s?(EUR|€|euro)", re.IGNORECASE)
TICKET_ID = re.compile(r"ARB-\d+")

# The latest guest message in the prompt decides the decision (the history contains earlier ones).
DECISIONS: dict[str, tuple[str, str]] = {
    "hotel": ("compensation_request", SOON_TEXT),  # 13:30 hotel / money
    "move to another": ("relocation", MOVE_TEXT),  # 17:10 move or money back
}


def decision_for(prompt: str) -> dict[str, Any]:
    best: tuple[int, tuple[str, str]] | None = None
    for key, spec in DECISIONS.items():
        pos = prompt.rfind(key)
        if pos >= 0 and (best is None or pos > best[0]):
            best = (pos, spec)
    case_type, text = best[1] if best else (HEATING, HEAT_TEXT)
    return {
        "reply": text,
        "text": text,
        "category": "new_issue",
        "case_type_id": case_type,
        "summary": "Flat without heating or hot water, boiler fault F.28",
        "what": "The boiler shows F.28 and the flat is cold",
        "why": "A family with a two year old is in the flat",
        "answered": False,
        "confidence": 0.9,
        "guest_frustration": 0.6,
        "needs_human": True,
        "handoff_reason": "technician needed",
        "tried": "electric heater suggested",
        "recommendation": "book a technician today",
        "priority_override": "urgent",
        "priority_override_reason": "no heating, young child",
        "web_search": "",
    }


PARTNER: dict[str, Any] = {
    "task_status": "waiting",
    "waiting_on": "ignition electrode part, arrives Monday",
    "due_at": "2026-11-30T08:00:00+01:00",
    "summary": "Ignition electrode broken; part arrives Monday, no safe temporary fix.",
}


class ScriptedLLM:
    """Partner notes get PARTNER, the guest update gets its text, guest turns get a decision."""

    async def generate_json[T: BaseModel](
        self,
        *,
        tier: Tier,
        system: str,
        prompt: str,
        schema: type[T],
        timeout_s: float = 20,
    ) -> LLMResult[T]:
        if schema is PartnerNote:
            payload: dict[str, Any] = PARTNER
        elif schema is GuestUpdate:
            payload = {"text": HEAT_TEXT}
        else:
            payload = decision_for(prompt)
        return LLMResult(
            value=schema.model_validate(payload),
            model=f"fake-{tier}",
            input_tokens=120,
            output_tokens=30,
            latency_ms=7,
        )


def triage() -> Classification:
    return Classification(
        answers={
            "category": Answer(value="status_update", confidence=0.95),
            "resolved": Answer(value=False, confidence=0.9),
            "urgency": Answer(value="high", confidence=0.9),
        },
        model="fake-decision",
        latency_ms=5,
        input_tokens=10,
    )


@pytest.fixture
async def directory(db):
    """Imports the data pack and seeds staff (field technicians included), as `seed-staff` does."""
    arbio = load_arbio(DATA_DIR)
    await import_arbio(db, arbio)
    await apply_staff(db, staff_from_people(arbio.people), hash_password("replay-test-password"))
    await db.commit()


def make_replayer(session_factory, playbook) -> Replayer:
    return Replayer(
        sessions=session_factory,
        clock=SimulatedClock(snapshot_at(DATA_DIR)),
        situation=load_situation("S01", DATA_DIR),
        playbook=playbook,
        llm=ScriptedLLM(),
        classifier=FakeClassifier([triage()]),
        notifier=RecordingNotifier(),
        hub=Hub(),
    )


async def heating_tickets(session) -> list[Ticket]:
    return list(
        (await session.execute(select(Ticket).where(Ticket.case_type == HEATING))).scalars().all()
    )


async def test_s01_replay_matches_plan_acceptance(directory, session_factory, playbook):
    replayer = make_replayer(session_factory, playbook)
    await replayer.bootstrap(DATA_DIR)
    fired: list[str] = []
    while (event := replayer.next_event(INCLUDE)) is not None:
        fired.append(event.hhmm)
        await replayer.fire(event)
        if event.hhmm in ("16:45", "17:10"):
            async with session_factory() as s:
                assert len(await heating_tickets(s)) == 1, f"one heating case after {event.hhmm}"
    assert fired == ["10:20", "13:30", "16:45", "17:10"]

    async with session_factory() as s:
        heating = await heating_tickets(s)
        assert len(heating) == 1
        ticket = heating[0]
        tasks = list(
            (await s.execute(select(TaskRow).where(TaskRow.ticket_id == ticket.id))).scalars()
        )
        # The guest ticket keeps only the guest's side; the on-site work is on the unit fix ticket.
        assert any(t.kind is TaskKind.guest_contact for t in tasks)
        assert not any(t.kind is TaskKind.fix for t in tasks)
        fix_ticket = (
            await s.execute(select(Ticket).where(Ticket.parent_id == ticket.id))
        ).scalar_one()
        fix_tasks = list(
            (await s.execute(select(TaskRow).where(TaskRow.ticket_id == fix_ticket.id))).scalars()
        )
        fix = next(t for t in fix_tasks if t.team == "maintenance")
        assert fix.assignee_name == "Haustechnik Kowalczyk"
        # 16:45 technician note: waiting, waiting_on, Monday due time.
        assert fix.status is TaskStatus.waiting
        assert fix.waiting_on
        assert fix.due_at is not None
        assert fix.due_at.astimezone(BERLIN).weekday() == 0  # Monday

        # 13:30 hotel / money: a Guest Experience task on a compensation case.
        compensation = (
            (await s.execute(select(Ticket).where(Ticket.case_type == "compensation_request")))
            .scalars()
            .all()
        )
        assert compensation, "13:30 opens a compensation case"
        comp_tasks = [
            t
            for c in compensation
            for t in (await s.execute(select(TaskRow).where(TaskRow.ticket_id == c.id))).scalars()
        ]
        assert any(t.team == "guest_experience" for t in comp_tasks)

        # 17:10 move: a relocation case with a central ops task.
        relocation = (
            (await s.execute(select(Ticket).where(Ticket.case_type == "relocation")))
            .scalars()
            .all()
        )
        assert relocation, "17:10 opens a relocation case"
        reloc_tasks = [
            t
            for c in relocation
            for t in (await s.execute(select(TaskRow).where(TaskRow.ticket_id == c.id))).scalars()
        ]
        assert any(t.team == "central_ops" for t in reloc_tasks)

        # "soon" wording without a time raises guest_waiting_without_time.
        flags = (
            (
                await s.execute(
                    select(TicketEventRow).where(TicketEventRow.kind == TicketEventKind.check_flag)
                )
            )
            .scalars()
            .all()
        )
        assert any(f.data.get("code") == "guest_waiting_without_time" for f in flags)

        holds = (
            (await s.execute(select(UnitHold).where(UnitHold.unit_id == S01_UNIT))).scalars().all()
        )
        assert any(h.status.value in ("active", "release_proposed") for h in holds)

        messages = list(
            (
                await s.execute(
                    select(Message).where(
                        Message.role == MessageRole.agent,
                        Message.at >= SNAPSHOT,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert messages, "agent messages written by the replay are stored"
        agent_texts = [m.text for m in messages]
        for text in agent_texts:
            assert not MONEY.search(text), text
            assert not TICKET_ID.search(text), text
        count = await s.scalar(select(func.count()).select_from(Ticket))
        assert count == 4  # heating, compensation, relocation, and the heating case's unit fix


async def test_s01_bootstrap_runs_once(directory, session_factory, playbook):
    replayer = make_replayer(session_factory, playbook)
    assert await replayer.bootstrap(DATA_DIR) is not None
    assert await replayer.bootstrap(DATA_DIR) is None


def test_guest_update_schema_is_text_only():
    assert set(GuestUpdate.model_fields) == {"text"}
