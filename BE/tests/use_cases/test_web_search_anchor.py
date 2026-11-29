from app.adapters.db.chat_repo import ReservationContext
from app.use_cases.handle_guest_message import _near_unit


def _ctx(address: str = "Lindenstrasse 12", city: str = "Berlin") -> ReservationContext:
    return ReservationContext(
        reservation_id="r",
        unit_id="u",
        unit_name="Loft",
        guest_first_name="Lena",
        language="en",
        scope_ids=frozenset(),
        unit_address=address,
        unit_city=city,
    )


def test_search_is_anchored_to_the_apartment():
    assert (
        _near_unit("nearest pharmacy", _ctx()) == "nearest pharmacy near Lindenstrasse 12, Berlin"
    )


def test_a_query_that_already_names_the_city_is_left_alone():
    assert _near_unit("pharmacy in berlin mitte", _ctx()) == "pharmacy in berlin mitte"


def test_unknown_location_leaves_the_query_unchanged():
    assert _near_unit("nearest pharmacy", _ctx("", "")) == "nearest pharmacy"
