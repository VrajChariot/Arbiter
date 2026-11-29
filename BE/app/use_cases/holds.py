"""Unit holds for a case, driven by the playbook's hold rule (plan C.9).

`auto` opens a unit fix ticket per unit (it holds the unit and asks the property manager);
`propose` only suggests one; `none` does nothing.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import HoldPlacer
from app.domain.playbook import Playbook
from app.domain.reconcile import Flag
from app.domain.tasks import Case, is_unit_defect
from app.ports.notifier import NotificationIn
from app.use_cases.unit_fix import ensure_apartment_ticket, open_unit_fix


@dataclass
class HoldOutcome:
    flags: list[Flag] = field(default_factory=list)
    fix_ticket_ids: list[uuid.UUID] = field(default_factory=list)
    notifications: list[NotificationIn] = field(default_factory=list)


async def place_holds_for_case(
    db: AsyncSession, case: Case, playbook: Playbook, now: datetime
) -> HoldOutcome:
    """Guest-facing text is never produced here.

    A problem of the apartment gets its own apartment ticket (the on-site work and the property
    manager's confirmation); the hold rule only decides whether the unit is blocked right away
    (`auto`), blockable with one click on that ticket (`propose`), or left alone (`none`)."""
    case_type = playbook.case(case.case_type) if case.case_type else None
    if case_type is None:
        return HoldOutcome()
    outcome = HoldOutcome()
    if not is_unit_defect(case_type):
        if case_type.hold.mode == "propose":
            # A guest-specific problem the manager may still decide to block the unit for.
            outcome.flags.append(_suggest(case.id))
        return outcome
    for unit_id in case.unit_ids:
        if case_type.hold.mode == "auto":
            fix = await open_unit_fix(
                db,
                source=case,
                unit_id=unit_id,
                kind=case_type.hold.kind,
                placed_by=HoldPlacer.agent,
                playbook=playbook,
                now=now,
            )
            if fix.created:
                outcome.fix_ticket_ids.append(fix.fix_ticket_id)
            outcome.flags.extend(fix.flags)
            outcome.notifications.extend(fix.notifications)
            continue
        apartment = await ensure_apartment_ticket(
            db,
            source=case,
            unit_id=unit_id,
            playbook=playbook,
            now=now,
            placed_by=HoldPlacer.agent,
        )
        if apartment.created:
            outcome.fix_ticket_ids.append(apartment.ticket_id)
            if case_type.hold.mode == "propose":
                outcome.flags.append(_suggest(apartment.ticket_id))
    return outcome


def _suggest(ticket_id: uuid.UUID) -> Flag:
    return Flag(
        ticket_id=ticket_id,
        code="hold_suggested",
        message="Consider holding the unit while this is open",
    )
