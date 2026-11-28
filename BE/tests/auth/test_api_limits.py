import threading

import pytest

from app.adapters.db.models import User
from app.auth.passwords import hash_password
from app.domain.auth import Role
from app.main import app
from tests.api.test_guest import decision, guest_session  # noqa: F401

PASSWORD = "correct horse battery"


@pytest.fixture
async def marco(db) -> User:
    user = User(
        email="marco@arbiter.test",
        name="Marco",
        role=Role.specialist,
        team="guest_comms",
        password_hash=hash_password(PASSWORD),
    )
    db.add(user)
    await db.commit()
    return user


async def test_password_check_runs_off_the_event_loop_thread(client, marco, monkeypatch):
    seen: list[int] = []

    def recording_verify(password: str, hashed: str) -> bool:
        seen.append(threading.get_ident())
        return False

    monkeypatch.setattr("app.api.auth.verify_password", recording_verify)
    r = await client.post("/api/auth/login", json={"email": marco.email, "password": "nope"})
    assert r.status_code == 401
    assert seen and seen[0] != threading.main_thread().ident


async def test_login_is_rate_limited_per_ip_and_email(client, marco):
    bad = {"email": marco.email, "password": "wrong"}
    for _ in range(10):
        assert (await client.post("/api/auth/login", json=bad)).status_code == 401
    r = await client.post("/api/auth/login", json=bad)
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) > 0

    # The limit is keyed by email: another account is not blocked by this one.
    other = await client.post(
        "/api/auth/login", json={"email": "nobody@arbiter.test", "password": "wrong"}
    )
    assert other.status_code == 401


@pytest.mark.usefixtures("guest_session")
async def test_guest_messages_are_rate_limited(client):
    app.state.llm.outcomes = [decision()]
    for _ in range(10):
        assert (await client.post("/api/guest/messages", json={"text": "hi"})).status_code == 200
    r = await client.post("/api/guest/messages", json={"text": "hi"})
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) > 0
