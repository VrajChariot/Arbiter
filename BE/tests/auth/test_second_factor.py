import json
import uuid

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.adapters.arbio_people import SeedUser
from app.adapters.db.models import User
from app.adapters.vonage.verify import VonageVerify
from app.auth.challenges import ChallengeStore
from app.auth.passwords import hash_password
from app.auth.ratelimit import RateLimiter
from app.cli import apply_staff, set_phone_cmd
from app.config import Settings
from app.domain.auth import Role
from app.main import app

PASSWORD = "correct horse battery"
CODE = "482913"
REQUEST_ID = "req-1"


class FakeVonage:
    """Mock of the Vonage Verify v2 routes behind httpx.MockTransport."""

    def __init__(self, *, start_status: int = 201) -> None:
        self.start_status = start_status
        self.starts: list[dict] = []
        self.checks: list[str] = []
        self.auth: list[str | None] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.auth.append(request.headers.get("authorization"))
        if request.method == "POST" and request.url.path == "/v2/verify":
            self.starts.append(json.loads(request.content))
            if self.start_status != 201:
                return httpx.Response(self.start_status, json={"error": "nope"})
            return httpx.Response(201, json={"request_id": REQUEST_ID})
        if request.method == "POST" and request.url.path == f"/v2/verify/{REQUEST_ID}":
            code = json.loads(request.content)["code"]
            self.checks.append(code)
            if code == CODE:
                return httpx.Response(200, json={"request_id": REQUEST_ID, "status": "completed"})
            return httpx.Response(400, json={"error": "The code provided does not match"})
        return httpx.Response(404)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def fake_vonage(client):
    fake = FakeVonage()
    app.state.second_factor = VonageVerify(
        api_key="key",
        api_secret="secret",
        brand="Arbiter Test",
        transport=httpx.MockTransport(fake.handler),
    )
    yield fake
    app.state.second_factor = None


@pytest.fixture
async def staff(db):
    marco = User(
        email="marco@arbiter.test",
        name="Marco",
        role=Role.specialist,
        team="guest_comms",
        password_hash=hash_password(PASSWORD),
        phone="+4915112345678",
    )
    lena = User(
        email="lena@arbiter.test",
        name="Lena",
        role=Role.manager,
        password_hash=hash_password(PASSWORD),
        phone="+4915199999999",
    )
    nophone = User(
        email="nophone@arbiter.test",
        name="No Phone",
        role=Role.specialist,
        password_hash=hash_password(PASSWORD),
    )
    db.add_all([marco, lena, nophone])
    await db.commit()
    return marco, lena, nophone


async def login(client, email="marco@arbiter.test", password=PASSWORD):
    return await client.post("/api/auth/login", json={"email": email, "password": password})


async def verify(client, challenge_id, code):
    return await client.post(
        "/api/auth/login/verify", json={"challenge_id": challenge_id, "code": code}
    )


async def test_full_flow_with_vonage(client, staff, fake_vonage):
    r = await login(client)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "second_factor_required" and body["me"] is None
    assert body["challenge_id"]
    assert "set-cookie" not in r.headers
    # Vonage got E.164 without "+", the brand, and basic auth.
    assert fake_vonage.starts == [
        {"brand": "Arbiter Test", "workflow": [{"channel": "sms", "to": "4915112345678"}]}
    ]
    assert fake_vonage.auth[0].startswith("Basic ")

    ok = await verify(client, body["challenge_id"], CODE)
    assert ok.status_code == 200
    done = ok.json()
    assert done["status"] == "ok" and done["me"]["email"] == "marco@arbiter.test"
    assert "arbiter_staff=" in ok.headers["set-cookie"].lower()
    assert (await client.get("/api/auth/me")).json()["email"] == "marco@arbiter.test"
    # Single use: the challenge is gone after success.
    assert (await verify(client, body["challenge_id"], CODE)).status_code == 401


async def test_wrong_code_is_generic_401(client, staff, fake_vonage):
    challenge = (await login(client)).json()["challenge_id"]
    r = await verify(client, challenge, "000000")
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid or expired code"
    assert "set-cookie" not in r.headers


async def test_attempt_limit_kills_challenge(client, staff, fake_vonage):
    challenge = (await login(client)).json()["challenge_id"]
    for _ in range(5):
        assert (await verify(client, challenge, "000000")).status_code == 401
    assert len(fake_vonage.checks) == 5
    # Even the right code is refused once the attempts are spent, and Vonage is not asked again.
    assert (await verify(client, challenge, CODE)).status_code == 401
    assert len(fake_vonage.checks) == 5


async def test_challenge_expires_after_five_minutes(client, staff, fake_vonage):
    clock = Clock()
    app.state.challenges = ChallengeStore(clock=clock)
    challenge = (await login(client)).json()["challenge_id"]
    clock.now += 5 * 60 - 1
    assert (await verify(client, challenge, "000000")).status_code == 401
    assert fake_vonage.checks == ["000000"]  # still live: Vonage was asked
    clock.now += 1
    assert (await verify(client, challenge, CODE)).status_code == 401
    assert fake_vonage.checks == ["000000"]  # expired: Vonage is not asked again


async def test_challenge_is_bound_to_the_user_who_passed_the_password(client, staff, fake_vonage):
    marco, lena, _ = staff
    challenge = (await login(client, "marco@arbiter.test")).json()["challenge_id"]
    r = await verify(client, challenge, CODE)
    assert r.status_code == 200
    assert r.json()["me"]["id"] == str(marco.id)
    assert r.json()["me"]["id"] != str(lena.id)


def test_challenge_store_binds_user_and_expires():
    clock = Clock()
    store = ChallengeStore(ttl_s=300, clock=clock)
    uid = uuid.uuid4()
    challenge = store.create(uid, "req-x")
    assert challenge.user_id == uid
    assert store.get(challenge.id) is challenge
    clock.now += 300
    assert store.get(challenge.id) is None


async def test_wrong_password_never_starts_a_challenge(client, staff, fake_vonage):
    r = await login(client, password="nope")
    assert r.status_code == 401
    assert fake_vonage.starts == []


async def test_user_without_phone_logs_in_as_today(client, staff, fake_vonage):
    r = await login(client, "nophone@arbiter.test")
    assert r.status_code == 200 and r.json()["status"] == "ok"
    assert fake_vonage.starts == []


async def test_provider_none_logs_in_as_today(client, staff):
    app.state.second_factor = None
    r = await login(client)
    assert r.status_code == 200 and r.json()["status"] == "ok"
    assert "arbiter_staff=" in r.headers["set-cookie"].lower()


async def test_vonage_start_failure_is_503_and_no_challenge(client, staff):
    fake = FakeVonage(start_status=500)
    app.state.second_factor = VonageVerify(
        api_key="k", api_secret="s", brand="B", transport=httpx.MockTransport(fake.handler)
    )
    r = await login(client)
    assert r.status_code == 503
    assert "set-cookie" not in r.headers
    assert app.state.challenges._items == {}


async def test_verify_rate_limited_like_login(client, staff, fake_vonage):
    app.state.login_limiter = RateLimiter(2, 300)
    challenge = (await login(client)).json()["challenge_id"]
    assert (await verify(client, challenge, "000000")).status_code == 401
    assert (await verify(client, challenge, "000000")).status_code == 401
    r = await verify(client, challenge, "000000")
    assert r.status_code == 429 and "Retry-After" in r.headers


async def test_unknown_challenge_is_401(client, staff, fake_vonage):
    assert (await verify(client, "nope", CODE)).status_code == 401


async def test_settings_require_vonage_credentials():
    with pytest.raises(ValidationError):
        Settings(
            database_url="postgresql+psycopg://x",
            session_secret="x" * 32,
            two_factor_provider="vonage",
            _env_file=None,
        )


async def test_blank_provider_means_none():
    s = Settings(database_url="postgresql+psycopg://x", session_secret="x" * 32, _env_file=None)
    assert s.two_factor_provider == "none"


async def test_set_phone_and_reseed_keeps_it(session_factory, staff):
    assert await set_phone_cmd("MARCO@arbiter.test", "+49 151 0000 0001") == 0
    assert await set_phone_cmd("marco@arbiter.test", "0151") == 1
    assert await set_phone_cmd("ghost@arbiter.test", "+4915100000002") == 1
    async with session_factory() as s:
        row = (await s.execute(select(User).where(User.email == "marco@arbiter.test"))).scalar_one()
        assert row.phone == "+4915100000001"
        # The directory has no phone for Marco: the reseed keeps the operator's number.
        await apply_staff(
            s,
            [SeedUser("marco@arbiter.test", "Marco", Role.specialist, "guest_comms", None)],
            hash_password(PASSWORD),
        )
        await s.commit()
    async with session_factory() as s:
        row = (await s.execute(select(User).where(User.email == "marco@arbiter.test"))).scalar_one()
        assert row.phone == "+4915100000001"
