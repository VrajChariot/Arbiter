from datetime import date

from app.domain.relocation import (
    GUARD_ARRIVAL_48H,
    GUARD_DOWNGRADE,
    GUARD_GROUP_SPLIT,
    GUARD_NO_FIT,
    Stay,
    UnitFacts,
    choose,
    execution_reasons,
    guard_reasons,
)

ORDER = (
    "same_building_same_type",
    "same_building_equal_or_better",
    "nearby_same_category",
    "city",
)


def unit(
    uid: str,
    *,
    building: str = "BLD-1",
    prop: str = "7001.7101",
    city: str = "7001",
    unit_type: str = "apartment",
    capacity: int = 4,
    beds: int = 2,
    area: float = 60.0,
    category: str = "entire_home",
) -> UnitFacts:
    return UnitFacts(
        id=uid,
        name=uid.upper(),
        building=building,
        property_id=prop,
        city=city,
        unit_type=unit_type,
        category=category,
        capacity=capacity,
        beds=beds,
        area=area,
    )


def stay(current: UnitFacts, *, guests: int = 4, hours: float = 200.0, group: bool = False) -> Stay:
    return Stay(
        unit=current,
        guests=guests,
        check_in=date(2026, 12, 1),
        check_out=date(2026, 12, 5),
        hours_to_arrival=hours,
        other_flat_same_guest=group,
    )


def test_prefers_same_building_same_type():
    current = unit("cur")
    same_type = unit("same")
    better = unit("better", unit_type="penthouse", area=90.0)
    choice = choose(
        stay(current), [current, better, same_type], frozenset({"same", "better"}), ORDER
    )
    assert choice is not None
    assert choice.unit.id == "same"
    assert choice.category == "same_building_same_type"
    assert choice.downgrade is False


def test_never_offers_a_unit_that_is_not_offerable():
    current = unit("cur")
    held = unit("held")
    free = unit("free", building="BLD-2", prop="7001.7102")
    choice = choose(stay(current), [current, held, free], frozenset({"free"}), ORDER)
    assert choice is not None and choice.unit.id == "free"


def test_fit_requires_guests_and_beds():
    current = unit("cur", capacity=4, beds=2)
    small = unit("small", capacity=2, beds=2)
    choice = choose(stay(current, guests=4), [current, small], frozenset({"small"}), ORDER)
    assert choice is None
    assert guard_reasons(stay(current), None) == [GUARD_NO_FIT]


def test_downgrade_is_flagged_and_needs_acceptance():
    current = unit("cur", area=80.0)
    smaller = unit("smaller", building="BLD-2", prop="7001.7102", area=40.0, category="entire_home")
    choice = choose(stay(current), [current, smaller], frozenset({"smaller"}), ORDER)
    assert choice is not None
    assert choice.downgrade is True
    assert execution_reasons(choice, downgrade_accepted=False) == [GUARD_DOWNGRADE]
    assert execution_reasons(choice, downgrade_accepted=True) == []


def test_other_city_is_never_a_candidate():
    current = unit("cur", city="7001")
    other = unit("vie", city="7002", prop="7002.7103")
    assert choose(stay(current), [current, other], frozenset({"vie"}), ORDER) is None


def test_arrival_within_48_hours_and_group_split_go_to_a_person():
    current = unit("cur")
    choice = unit("same")
    chosen = choose(stay(current), [current, choice], frozenset({"same"}), ORDER)
    assert guard_reasons(stay(current, hours=20.0), chosen) == [GUARD_ARRIVAL_48H]
    assert guard_reasons(stay(current, hours=200.0, group=True), chosen) == [GUARD_GROUP_SPLIT]
    assert guard_reasons(stay(current, hours=200.0), chosen) == []
