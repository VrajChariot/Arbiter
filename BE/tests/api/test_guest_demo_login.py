from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, update

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.clock import SimulatedClock
from app.adapters.db.models import AuthSession, Reservation, Unit
from app.auth.cookies import GUEST_COOKIE
from app.config import get_settings
from app.main import app

BERLIN = ZoneInfo("Europe/Berlin")
STAY_RANK = {"in_house": 0, "upcoming": 1, "past": 2}


@pytest.fixture
def demo_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "demo_mode", True)


@pytest.fixture
async def stays(client, db, demo_on):
    """Four reservations with fixed dates on 2026-11-28: in-house, upcoming, past, cancelled.

    Every other reservation is cancelled so the list holds only these four.
    """
    await import_arbio(db, load_arbio("data/arbio"))
    ids = list(
        (await db.execute(select(Reservation.id).order_by(Reservation.id).limit(4))).scalars()
    )
    in_house, upcoming, past, cancelled = ids
    dates = {
        in_house: (date(2026, 11, 26), date(2026, 11, 30), "scheduled"),
        upcoming: (date(2026, 12, 5), date(2026, 12, 8), "scheduled"),
        past: (date(2026, 11, 25), date(2026, 11, 28), "scheduled"),
        cancelled: (date(2026, 11, 26), date(2026, 11, 30), "cancelled"),
    }
    await db.execute(
        update(Reservation).where(Reservation.id.not_in(ids)).values(status="cancelled")
    )
    for rid, (check_in, check_out, status) in dates.items():
        row = await db.get(Reservation, rid)
        row.check_in, row.check_out, row.status = check_in, check_out, status
    await db.commit()
    app.state.clock = SimulatedClock(datetime(2026, 11, 28, 12, tzinfo=BERLIN))
    return {"in_house": in_house, "upcoming": upcoming, "past": past, "cancelled": cancelled}


async def test_demo_endpoints_404_when_demo_mode_off(client, db, monkeypatch):
    monkeypatch.setattr(get_settings(), "demo_mode", False)
    await import_arbio(db, load_arbio("data/arbio"))
    rid = (await db.execute(select(Reservation.id).limit(1))).scalar_one()
    assert (await client.get("/api/auth/guest/demo-accounts")).status_code == 404
    r = await client.post("/api/auth/guest/demo-login", json={"reservation_id": rid})
    assert r.status_code == 404


async def test_demo_accounts_order_and_exclusions(client, stays):
    r = await client.get("/api/auth/guest/demo-accounts")
    assert r.status_code == 200
    body = r.json()
    assert [a["reservation_id"] for a in body] == [
        stays["in_house"],
        stays["upcoming"],
        stays["past"],
    ]
    assert [a["stay"] for a in body] == ["in_house", "upcoming", "past"]
    assert all(a["reservation_id"] != stays["cancelled"] for a in body)


async def test_demo_accounts_limited_to_20(client, stays, db):
    source = await db.get(Reservation, stays["in_house"])
    for i in range(25):
        db.add(
            Reservation(
                id=f"rsv-limit-{i:02d}",
                unit_id=source.unit_id,
                guest_id=source.guest_id,
                check_in=source.check_in,
                check_out=source.check_out,
                status="scheduled",
                raw=source.raw,
            )
        )
    await db.commit()
    r = await client.get("/api/auth/guest/demo-accounts")
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 20
    ranks = [STAY_RANK[a["stay"]] for a in body]
    assert ranks == sorted(ranks)


async def test_demo_login_sets_cookie_and_revokes_previous_session(client, stays):
    first = await client.post(
        "/api/auth/guest/demo-login", json={"reservation_id": stays["in_house"]}
    )
    assert first.status_code == 200
    assert first.json()["reservation_id"] == stays["in_house"]
    old_token = client.cookies.get(GUEST_COOKIE)
    assert old_token

    second = await client.post(
        "/api/auth/guest/demo-login", json={"reservation_id": stays["upcoming"]}
    )
    assert second.status_code == 200
    assert second.json()["reservation_id"] == stays["upcoming"]
    assert client.cookies.get(GUEST_COOKIE) != old_token

    stale = await client.get(
        "/api/auth/guest/me", headers={"Cookie": f"{GUEST_COOKIE}={old_token}"}
    )
    assert stale.status_code == 401
    current = await client.get("/api/auth/guest/me")
    assert current.status_code == 200
    assert current.json()["reservation_id"] == stays["upcoming"]


async def test_demo_login_refuses_cancelled_and_unknown(client, stays):
    cancelled = await client.post(
        "/api/auth/guest/demo-login", json={"reservation_id": stays["cancelled"]}
    )
    assert cancelled.status_code == 409
    unknown = await client.post(
        "/api/auth/guest/demo-login", json={"reservation_id": "rsv-does-not-exist"}
    )
    assert unknown.status_code == 404


async def test_demo_login_issues_link_without_creator(client, stays, db):
    await client.post("/api/auth/guest/demo-login", json={"reservation_id": stays["in_house"]})
    session = (
        (
            await db.execute(
                select(AuthSession).where(AuthSession.reservation_id == stays["in_house"])
            )
        )
        .scalars()
        .first()
    )
    assert session is not None
    assert session.link_id is not None


async def test_booking_returns_stay_details(client, stays, db):
    await client.post("/api/auth/guest/demo-login", json={"reservation_id": stays["in_house"]})
    r = await client.get("/api/guest/booking")
    assert r.status_code == 200
    body = r.json()
    reservation = await db.get(Reservation, stays["in_house"])
    unit = await db.get(Unit, reservation.unit_id)
    composition = (reservation.raw.get("guest") or {}).get("composition") or {}
    assert body["reservation_id"] == stays["in_house"]
    assert body["unit_name"] == unit.name
    assert body["address"] == unit.address
    assert body["city"] == unit.city
    assert body["nights"] == 4
    assert body["check_in"] == "2026-11-26"
    assert body["check_out"] == "2026-11-30"
    assert body["guests"] == int(composition.get("numberOfGuests") or 0)
    assert body["guest_first_name"]
    assert body["language"]


async def test_booking_requires_guest_cookie(client):
    assert (await client.get("/api/guest/booking")).status_code == 401
