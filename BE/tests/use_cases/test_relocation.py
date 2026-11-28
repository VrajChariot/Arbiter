"""Plan C.9: a flat with a defect is offered one replacement; the guest's yes moves the stay.

Offer turn: one replacement hold, one defect hold on the flat the guest is in, one offer text.
Yes turn: the reservation moves, the replacement hold is released, check-in details are sent,
calendar and information tasks open, and the team is notified.
"""

from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy import select

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.arbio_people import staff_from_people
from app.adapters.db.models import Reservation, TaskRow, Ticket, TicketEventRow, UnitHold
from app.auth.passwords import hash_password
from app.cli import apply_staff
from app.domain.enums import TicketEventKind
from app.ports.llm import LLMResult, Tier
from app.use_cases.handle_guest_message import handle_guest_message
from tests.fakes import RecordingNotifier

DATA_DIR = "data/arbio"
PASS = "shower-test-password"
RSV = "rsv-0a334b7e3d49"  # Hofgarten Classic 3, 2-6 Dec: free replacements, arrival > 48 h away
NOW = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)


def _decision(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "reply": "I am sorry about the shower.",
        "text": "I am sorry about the shower.",
        "category": "new_issue",
        "case_type_id": "relocation",
        "summary": "Shower broken, guest may move",
        "what": "No hot water",
        "why": "Flat unusable",
        "answered": False,
        "confidence": 0.9,
        "guest_frustration": 0.2,
        "needs_human": False,
        "needs_relocation": False,
        "relocation_accepted": False,
        "downgrade_accepted": False,
        "handoff_reason": "",
        "tried": "",
        "recommendation": "",
        "priority_override": "none",
        "priority_override_reason": "",
        "web_search": "",
    }
    payload.update(overrides)
    return payload


class ScriptedLLM:
    def __init__(self, outcomes: list[dict[str, Any]]) -> None:
        self.outcomes = outcomes
        self.calls = 0

    async def generate_json[T: BaseModel](
        self,
        *,
        tier: Tier,
        system: str,
        prompt: str,
        schema: type[T],
        timeout_s: float = 20,
    ) -> LLMResult[T]:
        payload = self.outcomes[min(self.calls, len(self.outcomes) - 1)]
        self.calls += 1
        return LLMResult(
            value=schema.model_validate(payload),
            model=f"fake-{tier}",
            input_tokens=1,
            output_tokens=1,
            latency_ms=1,
        )


async def _setup(db) -> None:
    arbio = load_arbio(DATA_DIR)
    await import_arbio(db, arbio)
    await apply_staff(db, staff_from_people(arbio.people), hash_password(PASS))
    await db.commit()


async def test_offer_then_yes_moves_the_guest(db, playbook):
    await _setup(db)
    original = (
        await db.execute(sa.select(Reservation.unit_id).where(Reservation.id == RSV))
    ).scalar_one()
    notifier = RecordingNotifier()

    offer = ScriptedLLM([_decision(needs_relocation=True)])
    await handle_guest_message(
        db,
        llm=offer,
        playbook=playbook,
        reservation_id=RSV,
        text="The shower has no hot water, can we move flats?",
        now=NOW,
        notifier=notifier,
    )
    ticket = (await db.execute(select(Ticket).where(Ticket.case_type == "relocation"))).scalar_one()
    assert (ticket.state or {}).get("relocation", {}).get("status") == "offered", ticket.state
    to_unit = ticket.state["relocation"]["to_unit_id"]
    assert to_unit != original
    holds = (await db.execute(select(UnitHold))).scalars().all()
    assert {h.unit_id for h in holds} == {original, to_unit}
    assert (
        await db.execute(
            select(TicketEventRow).where(
                TicketEventRow.ticket_id == ticket.id,
                TicketEventRow.kind == TicketEventKind.relocation_offered,
            )
        )
    ).scalars().first() is not None
    assert (
        await db.execute(sa.select(Reservation.unit_id).where(Reservation.id == RSV))
    ).scalar_one() == original

    yes = ScriptedLLM([_decision(text="Yes please", relocation_accepted=True)])
    await handle_guest_message(
        db,
        llm=yes,
        playbook=playbook,
        reservation_id=RSV,
        text="Yes, please move me.",
        now=NOW,
        notifier=notifier,
    )
    moved = (
        await db.execute(sa.select(Reservation.unit_id).where(Reservation.id == RSV))
    ).scalar_one()
    assert moved == to_unit
    released = (
        (await db.execute(select(UnitHold).where(UnitHold.unit_id == to_unit))).scalars().all()
    )
    assert all(h.released_at is not None for h in released)
    kinds = {
        t.kind
        for t in (await db.execute(select(TaskRow).where(TaskRow.ticket_id == ticket.id))).scalars()
    }
    assert {"calendar", "info"} <= {str(k.value if hasattr(k, "value") else k) for k in kinds}
    assert ticket.state["relocation"]["status"] == "moved"
    assert any(d.kind == "relocation" for d in notifier.recorded)


async def test_no_answer_is_not_a_yes(db, playbook):
    await _setup(db)
    original = (
        await db.execute(sa.select(Reservation.unit_id).where(Reservation.id == RSV))
    ).scalar_one()
    notifier = RecordingNotifier()
    await handle_guest_message(
        db,
        llm=ScriptedLLM([_decision(needs_relocation=True)]),
        playbook=playbook,
        reservation_id=RSV,
        text="The shower is broken.",
        now=NOW,
        notifier=notifier,
    )
    await handle_guest_message(
        db,
        llm=ScriptedLLM([_decision(text="Hm, not sure")]),
        playbook=playbook,
        reservation_id=RSV,
        text="Hm, let me think.",
        now=NOW,
        notifier=notifier,
    )
    ticket = (await db.execute(select(Ticket).where(Ticket.case_type == "relocation"))).scalar_one()
    assert ticket.state["relocation"]["status"] == "needs_person"
    stay_unit = (
        await db.execute(sa.select(Reservation.unit_id).where(Reservation.id == RSV))
    ).scalar_one()
    assert stay_unit == original
