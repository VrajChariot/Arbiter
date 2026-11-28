import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
import pytest_asyncio
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# Never touch the dev database: point the app at the test DB before app modules import settings.
_TEST_URL = (
    os.environ.get("TEST_DATABASE_URL")
    or "postgresql+psycopg://arbiter:arbiter@localhost:5432/arbiter_test"
)
os.environ["DATABASE_URL"] = _TEST_URL
os.environ.setdefault("SESSION_SECRET", "x" * 64)

from pathlib import Path  # noqa: E402

from app.adapters.clock import SystemClock  # noqa: E402
from app.adapters.db.models import Base  # noqa: E402
from app.adapters.playbook.yaml_provider import YamlPlaybookProvider  # noqa: E402
from app.auth.challenges import ChallengeStore  # noqa: E402
from app.auth.ratelimit import (  # noqa: E402
    GUEST_MESSAGE_WINDOW_S,
    GUEST_MESSAGES,
    LOGIN_ATTEMPTS,
    LOGIN_WINDOW_S,
    RateLimiter,
)
from app.db import get_db  # noqa: E402
from app.domain.playbook import Playbook  # noqa: E402
from app.main import app  # noqa: E402
from app.realtime.hub import Hub  # noqa: E402
from tests.fakes import FakeClassifier, FakeLLM, FakeWebLookup, RecordingNotifier  # noqa: E402

PLAYBOOK_PATH = Path(__file__).resolve().parents[1] / "playbook" / "playbook.yaml"


@pytest_asyncio.fixture(scope="session")
async def engine():
    eng = create_async_engine(_TEST_URL, connect_args={"prepare_threshold": None})
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def session_factory(engine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    yield async_sessionmaker(engine, expire_on_commit=False)
    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(sa.text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))


@pytest_asyncio.fixture
async def db(session_factory) -> AsyncIterator[AsyncSession]:
    async with session_factory() as session:
        yield session


@pytest_asyncio.fixture
async def client(session_factory) -> AsyncIterator[AsyncClient]:
    async def _get_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = _get_db
    # httpx's ASGITransport does not run the lifespan, so provide what it would.
    app.state.playbook = YamlPlaybookProvider(PLAYBOOK_PATH)
    app.state.hub = Hub()
    app.state.login_limiter = RateLimiter(LOGIN_ATTEMPTS, LOGIN_WINDOW_S)
    app.state.guest_message_limiter = RateLimiter(GUEST_MESSAGES, GUEST_MESSAGE_WINDOW_S)
    app.state.challenges = ChallengeStore()
    app.state.second_factor = None
    app.state.llm = FakeLLM()
    app.state.classifier = FakeClassifier([])
    app.state.web_lookup = FakeWebLookup()
    app.state.notifier = RecordingNotifier()
    app.state.clock = SystemClock()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture(scope="session")
def playbook() -> Playbook:
    return YamlPlaybookProvider(PLAYBOOK_PATH).get()


@pytest.fixture
def now() -> datetime:
    # Saturday 28 Nov 2026, 10:00 Berlin: the snapshot time of the mock data.
    return datetime(2026, 11, 28, 9, 0, tzinfo=UTC)
