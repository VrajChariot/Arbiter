import logging
from functools import partial

import httpx
import pytest
from sqlalchemy import select

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db.models import Guest, Message, Reservation, User
from app.adapters.gradium import voice as gradium_voice
from app.auth.passwords import hash_password
from app.config import get_settings
from app.domain.auth import Role
from app.main import app
from app.use_cases.guest_links import issue_guest_link

RSV = "rsv-3eeb36b503f1"
PASSWORD = "correct horse battery"
TOKEN = "tok-secret-123456"
EXPIRES = "2026-11-28T18:02:01.995283Z"


@pytest.fixture
def api_key(monkeypatch) -> str:
    monkeypatch.setattr(get_settings(), "gradium_api_key", "gradium-test-key")
    monkeypatch.setattr(get_settings(), "gradium_voice_id_en", "VOICE_EN")
    monkeypatch.setattr(get_settings(), "gradium_voice_id_de", "VOICE_DE")
    return "gradium-test-key"


def mock_gradium(monkeypatch, handler) -> list[httpx.Request]:
    """Routes the token call through httpx.MockTransport; records every request it receives."""
    seen: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    transport = httpx.MockTransport(recording)
    monkeypatch.setattr(
        "app.api.voice.fetch_voice_token",
        partial(gradium_voice.fetch_voice_token, transport=transport),
    )
    return seen


def ok_token(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"token": TOKEN, "expires_at": EXPIRES})


@pytest.fixture
async def guest_session(client, db):
    await import_arbio(db, load_arbio("data/arbio"))
    url = await issue_guest_link(db, RSV, None)
    token = url.rsplit("/g/", 1)[1]
    await db.commit()
    r = await client.post("/api/auth/guest/exchange", json={"token": token})
    assert r.status_code == 200
    return r


async def test_voice_token_requires_guest_cookie(client, api_key, monkeypatch):
    seen = mock_gradium(monkeypatch, ok_token)
    r = await client.post("/api/voice/token")
    assert r.status_code == 401
    assert seen == []


async def test_staff_cookie_is_not_a_guest_session(client, db, api_key, monkeypatch):
    db.add(
        User(
            email="marco@arbiter.test",
            name="Marco",
            role=Role.specialist,
            team="guest_comms",
            password_hash=hash_password(PASSWORD),
        )
    )
    await db.commit()
    login = await client.post(
        "/api/auth/login", json={"email": "marco@arbiter.test", "password": PASSWORD}
    )
    assert login.status_code == 200
    seen = mock_gradium(monkeypatch, ok_token)
    r = await client.post("/api/voice/token")
    assert r.status_code == 401
    assert seen == []


async def test_guest_gets_token_with_english_voice(client, guest_session, api_key, monkeypatch):
    seen = mock_gradium(monkeypatch, ok_token)
    r = await client.post("/api/voice/token")
    assert r.status_code == 200
    body = r.json()
    assert body["token"] == TOKEN
    assert body["expires_at"].startswith("2026-11-28T18:02:01")
    assert body["voice_id"] == "VOICE_EN"
    assert body["language"] == "en"
    assert len(seen) == 1
    assert seen[0].headers["x-api-key"] == "gradium-test-key"
    assert str(seen[0].url) == "https://api.gradium.ai/api/api-keys/token"


async def test_german_guest_gets_german_voice(client, db, guest_session, api_key, monkeypatch):
    reservation = await db.get(Reservation, RSV)
    guest = await db.get(Guest, reservation.guest_id)
    guest.language = "de"
    await db.commit()
    mock_gradium(monkeypatch, ok_token)
    r = await client.post("/api/voice/token")
    assert r.status_code == 200
    assert r.json()["voice_id"] == "VOICE_DE"
    assert r.json()["language"] == "de"


async def test_gradium_error_is_502_and_token_is_never_logged(
    client, guest_session, api_key, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    mock_gradium(monkeypatch, lambda request: httpx.Response(500, text=TOKEN))
    r = await client.post("/api/voice/token")
    assert r.status_code == 502
    assert r.json() == {"detail": "Voice is unavailable"}
    assert TOKEN not in r.text
    assert TOKEN not in caplog.text


async def test_malformed_gradium_body_is_502(client, guest_session, api_key, monkeypatch):
    mock_gradium(monkeypatch, lambda request: httpx.Response(200, json={"unexpected": True}))
    r = await client.post("/api/voice/token")
    assert r.status_code == 502
    assert r.json() == {"detail": "Voice is unavailable"}


async def test_missing_api_key_is_502_without_calling_gradium(client, guest_session, monkeypatch):
    monkeypatch.setattr(get_settings(), "gradium_api_key", "")
    seen = mock_gradium(monkeypatch, ok_token)
    r = await client.post("/api/voice/token")
    assert r.status_code == 502
    assert r.json() == {"detail": "Voice is unavailable"}
    assert seen == []


async def test_voice_channel_is_stored_on_guest_message(client, db, guest_session):
    app.state.llm.outcomes = [
        {
            "reply": "Sorry about that, I have told the team.",
            "category": "new_issue",
            "case_type_id": "no_heating_hot_water",
            "summary": "Dripping tap",
            "what": "Tap is dripping.",
            "why": "Guest reports a leak.",
            "answered": True,
        }
    ]
    r = await client.post(
        "/api/guest/requests", json={"text": "The tap is dripping", "channel": "voice"}
    )
    assert r.status_code == 200
    stored = (
        await db.execute(select(Message).where(Message.text == "The tap is dripping"))
    ).scalar_one()
    assert stored.llm_meta == {"channel": "voice"}


async def test_unknown_channel_is_rejected(client, guest_session):
    r = await client.post("/api/guest/requests", json={"text": "hi", "channel": "fax"})
    assert r.status_code == 422
