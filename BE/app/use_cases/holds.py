"""Unit holds for a case, driven by the playbook's hold rule (plan C.9). Not wired into ingest."""

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.unit_availability import PostgresUnitAvailability
from app.domain.enums import HoldPlacer
from app.domain.playbook import Playbook
from app.domain.reconcile import Flag
from app.domain.tasks import Case
from app.ports.availability import HoldExists


async def place_holds_for_case(
    db: AsyncSession, case: Case, playbook: Playbook, now: datetime
) -> list[Flag]:
    """`auto` places one hold per unit of the case (idempotent); `propose` only suggests one;
    `none` does nothing. Guest-facing text is never produced here."""
    case_type = playbook.case(case.case_type) if case.case_type else None
    if case_type is None or case_type.hold.mode == "none":
        return []
    if case_type.hold.mode == "propose":
        return [
            Flag(
                ticket_id=case.id,
                code="hold_suggested",
                message="Consider holding the unit while this is open",
            )
        ]
    availability = PostgresUnitAvailability(db)
    for unit_id in case.unit_ids:
        try:
            await availability.place_hold(
                unit_id=unit_id,
                ticket_id=case.id,
                kind=case_type.hold.kind,
                reason=case.title,
                placed_by=HoldPlacer.agent,
                now=now,
            )
        except HoldExists:
            pass
        case.has_active_hold = True
    return []
