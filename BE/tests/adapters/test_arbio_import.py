from sqlalchemy import func, select

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.arbio_people import staff_from_people
from app.adapters.db.models import Guest, Reservation, Unit
from app.domain.auth import Role


async def test_import_counts_match_files_and_is_idempotent(db):
    ds = load_arbio("data/arbio")
    first = await import_arbio(db, ds)
    second = await import_arbio(db, ds)
    await db.commit()
    assert first == second
    assert first["orphans"] == []
    assert first["units"] == len(ds.units) == 10
    assert first["reservations"] == len(ds.reservations) == 95
    for model, n in ((Unit, 10), (Guest, 95), (Reservation, 95)):
        assert (await db.execute(select(func.count()).select_from(model))).scalar_one() == n


async def test_unit_resolves_address_city_and_layers(db):
    await import_arbio(db, load_arbio("data/arbio"))
    await db.commit()
    unit = await db.get(Unit, "unt-a80ad179fd0b")
    assert unit.name == "Lindenhof Loft 31"
    assert unit.address == "Lindenhofer Straße 38, 10437 Berlin"  # inherited from the property
    assert unit.city == "Berlin"
    assert set(unit.raw) == {"unit", "building", "property", "city"}


async def test_orphan_reservations_are_skipped(db):
    ds = load_arbio("data/arbio")
    ds.reservations.append(
        {**ds.reservations[0], "resourceId": "rsv-orphan", "unitResourceId": "nope"}
    )
    result = await import_arbio(db, ds)
    assert result["orphans"] == ["rsv-orphan"]
    assert result["reservations"] == 95


async def test_guest_language_and_inline_guest_id(db):
    await import_arbio(db, load_arbio("data/arbio"))
    await db.commit()
    guest = await db.get(Guest, "rsv-0a334b7e3d49-guest")  # Laura Bianchi
    assert guest.language == "it" and guest.name == "Laura Bianchi"


def test_staff_derived_from_people():
    users = {u.name: u for u in staff_from_people(load_arbio("data/arbio").people)}
    assert users["Lena Hartmann"].role is Role.specialist
    assert users["Jonas Albrecht"].role is Role.manager
    assert users["Haustechnik Kowalczyk"].role is Role.field
    assert "Felix Brandt" not in users  # Central Ops has no console login
    assert "Olena Shevchenko" not in users  # individual cleaners have no email
