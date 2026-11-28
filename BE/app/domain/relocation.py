"""Relocation (plan C.9): which replacement a guest is offered, and when a person decides.

Pure: no DB, no vendor SDK. Rank order comes from the playbook (`relocation.candidate_order`)."""

from dataclasses import dataclass
from datetime import date

RANK_CATEGORIES = (
    "same_building_same_type",
    "same_building_equal_or_better",
    "nearby_same_category",
    "city",
)
GUARD_NO_FIT = "no_candidate_fits"
GUARD_GROUP_SPLIT = "group_split"
GUARD_ARRIVAL_48H = "arrival_within_48h"
GUARD_DOWNGRADE = "downgrade_not_accepted"
ARRIVAL_WINDOW_HOURS = 48


@dataclass(frozen=True)
class UnitFacts:
    id: str
    name: str
    building: str | None  # building idReference, e.g. BLD-9031
    property_id: str | None  # pms path of the property, e.g. 7001.7101
    city: str | None  # pms id of the city, e.g. 7001
    unit_type: str | None  # studio / apartment / penthouse
    category: str | None
    capacity: int  # maxOccupancy
    beds: int
    area: float | None


@dataclass(frozen=True)
class Stay:
    unit: UnitFacts  # the defective unit the guest is in now
    guests: int
    check_in: date
    check_out: date
    hours_to_arrival: float  # negative once the guest has arrived
    other_flat_same_guest: bool  # group split: the same guest holds a stay in another flat


@dataclass(frozen=True)
class Choice:
    unit: UnitFacts
    category: str
    downgrade: bool


def _category(current: UnitFacts, cand: UnitFacts) -> str | None:
    if cand.city is None or cand.city != current.city:
        return None
    same_building = cand.building is not None and cand.building == current.building
    if same_building and cand.unit_type == current.unit_type:
        return "same_building_same_type"
    if (
        same_building
        and cand.capacity >= current.capacity
        and cand.beds >= current.beds
        and (cand.area or 0) >= (current.area or 0)
    ):
        return "same_building_equal_or_better"
    if cand.property_id == current.property_id and cand.category == current.category:
        return "nearby_same_category"
    return "city"


def fits(stay: Stay, cand: UnitFacts) -> bool:
    return cand.capacity >= stay.guests and cand.beds >= stay.unit.beds


def choose(
    stay: Stay,
    units: list[UnitFacts],
    offerable_ids: frozenset[str],
    order: tuple[str, ...] = RANK_CATEGORIES,
) -> Choice | None:
    """The best offerable unit that fits the guests and beds, by playbook order (None if none)."""
    ranked: list[tuple[int, float, str, Choice]] = []
    for cand in units:
        if cand.id == stay.unit.id or cand.id not in offerable_ids or not fits(stay, cand):
            continue
        category = _category(stay.unit, cand)
        if category is None:
            continue
        rank = order.index(category)
        downgrade = category in ("nearby_same_category", "city") or (cand.area or 0) < (
            stay.unit.area or 0
        )
        area_gap = abs((cand.area or 0) - (stay.unit.area or 0))
        ranked.append((rank, area_gap, cand.id, Choice(cand, category, downgrade)))
    if not ranked:
        return None
    ranked.sort(key=lambda r: (r[0], r[1], r[2]))
    return ranked[0][3]


def guard_reasons(stay: Stay, choice: Choice | None) -> list[str]:
    """Reasons a person must decide before any offer goes out. Empty means the agent may offer."""
    reasons: list[str] = []
    if choice is None:
        reasons.append(GUARD_NO_FIT)
    if stay.other_flat_same_guest:
        reasons.append(GUARD_GROUP_SPLIT)
    if 0 <= stay.hours_to_arrival < ARRIVAL_WINDOW_HOURS:
        reasons.append(GUARD_ARRIVAL_48H)
    return reasons


def execution_reasons(choice: Choice, downgrade_accepted: bool) -> list[str]:
    """Reasons a person must decide before the move is executed on the guest's yes."""
    if choice.downgrade and not downgrade_accepted:
        return [GUARD_DOWNGRADE]
    return []
