import time
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated

import pytest
from fastapi import Depends
from sqlalchemy import update
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db.models import AuthSession, GuestAccessLink, User
from app.auth.deps import require_roles
from app.auth.field_links import (
    FieldLinkExpired,
    FieldLinkInvalid,
    sign_field_link,
    verify_field_link,
)
from app.auth.passwords import hash_password
from app.auth.tokens import hash_token
from app.domain.auth import Role, StaffMe
from app.main import app
from app.use_cases.guest_links import issue_guest_link, link_expiry

PASSWORD = "correct horse battery"


@pytest.fixture
async def staff(db):
    marco = User(
        email="marco@arbiter.test",
        name="Marco",
        role=Role.specialist,
        team="guest_comms",
        password_hash=hash_password(PASSWORD),
    )
    tomasz = User(email="tomasz@arbiter.test", name="Tomasz", role=Role.field, team="maintenance")
    db.add_all([marco, tomasz])
    await db.commit()
    return marco, tomasz


@pytest.fixture
async def directory(db):
    await import_arbio(db, load_arbio("data/arbio"))
    await db.commit()


async def login(client, email="marco@arbiter.test", password=PASSWORD):
    return await client.post("/api/auth/login", json={"email": email, "password": password})


async def test_login_sets_cookie_and_me(client, staff):
    r = await login(client)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["me"]["role"] == "specialist"
    cookie = r.headers["set-cookie"].lower()
    assert "arbiter_staff=" in cookie and "httponly" in cookie
    assert "path=/api" in cookie and "samesite=lax" in cookie
    me = await client.get("/api/auth/me")
    assert me.status_code == 200 and me.json()["email"] == "marco@arbiter.test"


async def test_email_is_normalised(client, staff):
    assert (await login(client, email="  Marco@Arbiter.TEST ")).status_code == 200


async def test_failures_are_indistinguishable(client, staff):
    wrong = await login(client, password="nope")
    unknown = await login(client, email="ghost@arbiter.test")
    field = await login(client, email="tomasz@arbiter.test")
    assert wrong.status_code == unknown.status_code == field.status_code == 401
    assert wrong.json() == unknown.json() == field.json() == {"detail": "Invalid email or password"}


async def test_logout_revokes_session(client, staff):
    await login(client)
    old = client.cookies["arbiter_staff"]
    assert (await client.post("/api/auth/logout")).status_code == 204
    client.cookies.set("arbiter_staff", old, path="/api")
    assert (await client.get("/api/auth/me")).status_code == 401
    # idempotent
    assert (await client.post("/api/auth/logout")).status_code == 204


async def test_expired_session_is_rejected(client, staff, db):
    await login(client)
    await db.execute(
        update(AuthSession).values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
    )
    await db.commit()
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_unauthenticated_me(client):
    r = await client.get("/api/auth/me")
    assert r.status_code == 401 and r.json() == {"detail": "Not authenticated"}


async def test_role_guard_returns_403(client, staff):
    @app.get("/api/_test/manager-only")
    async def manager_only(_: Annotated[StaffMe, Depends(require_roles(Role.manager))]):
        return {"ok": True}

    await login(client)
    r = await client.get("/api/_test/manager-only")
    assert r.status_code == 403 and r.json() == {"detail": "Forbidden"}


async def test_guest_link_exchange(client, staff, directory, db):
    marco, _ = staff
    url = await issue_guest_link(db, "rsv-3eeb36b503f1", marco.id)
    await db.commit()
    token = url.rsplit("/g/", 1)[1]
    r = await client.post("/api/auth/guest/exchange", json={"token": token})
    assert r.status_code == 200
    body = r.json()
    assert body["reservation_id"] == "rsv-3eeb36b503f1"
    assert body["unit_name"] == "Lindenhof Loft 31" and body["guest_name"] == "Anna Zielińska"
    assert "arbiter_guest=" in r.headers["set-cookie"]
    assert (await client.get("/api/auth/guest/me")).status_code == 200
    # Separate principals: the guest cookie is not a staff session and vice versa.
    assert (await client.get("/api/auth/me")).status_code == 401
    # Links are reusable until expiry.
    assert (await client.post("/api/auth/guest/exchange", json={"token": token})).status_code == 200


async def test_staff_cookie_is_not_a_guest_session(client, staff):
    await login(client)
    assert (await client.get("/api/auth/guest/me")).status_code == 401


async def test_revoked_or_unknown_guest_link(client, staff, directory, db):
    url = await issue_guest_link(db, "rsv-3eeb36b503f1", None)
    token = url.rsplit("/g/", 1)[1]
    await db.execute(
        update(GuestAccessLink)
        .where(GuestAccessLink.token_hash == hash_token(token))
        .values(revoked_at=datetime.now(UTC))
    )
    await db.commit()
    for t in (token, "garbage"):
        r = await client.post("/api/auth/guest/exchange", json={"token": t})
        assert r.status_code == 401
        assert r.json() == {"detail": "This link is invalid or has expired"}


async def test_issue_guest_link_endpoint(client, staff, directory):
    assert (await client.post("/api/reservations/rsv-3eeb36b503f1/guest-link")).status_code == 401
    await login(client)
    ok = await client.post("/api/reservations/rsv-3eeb36b503f1/guest-link")
    assert ok.status_code == 200 and "/g/" in ok.json()["url"]
    assert (await client.post("/api/reservations/nope/guest-link")).status_code == 404


def test_guest_link_expiry_covers_past_mock_dates():
    now = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)
    assert link_expiry(date(2026, 6, 15), now) == now + timedelta(days=7)
    assert link_expiry(date(2026, 12, 20), now) == datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


def test_field_link_roundtrip_tamper_and_expiry(monkeypatch):
    t, u = uuid.uuid4(), uuid.uuid4()
    token = sign_field_link(t, u)
    claims = verify_field_link(token)
    assert (claims.ticket_id, claims.user_id) == (t, u)
    with pytest.raises(FieldLinkInvalid):
        verify_field_link(token[:-2] + ("AA" if token[-2:] != "AA" else "BB"))
    real = time.time()
    monkeypatch.setattr(time, "time", lambda: real + 8 * 24 * 3600)
    with pytest.raises(FieldLinkExpired):
        verify_field_link(token)


def test_ws_rejected_without_cookie():
    with TestClient(app) as tc:
        for path in ("/api/ws/staff", "/api/ws/guest"):
            with pytest.raises(WebSocketDisconnect) as exc:
                with tc.websocket_connect(path):
                    pass
            assert exc.value.code == 4401


async def test_playbook_endpoint_requires_staff(client, staff):
    assert (await client.get("/api/playbook")).status_code == 401
    await login(client)
    r = await client.get("/api/playbook")
    assert r.status_code == 200
    assert {c["id"] for c in r.json()["case_types"]} >= {"lockout_access", "house_info"}
