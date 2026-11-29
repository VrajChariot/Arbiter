import asyncio
import socket
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
import uvicorn
from httpx import ASGITransport, AsyncClient

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db.models import User
from app.auth.passwords import hash_password
from app.domain.auth import Role
from app.main import app
from tests.fakes import FakeLLM

PASSWORD = "correct horse battery"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest_asyncio.fixture
async def live_server(client) -> AsyncIterator[str]:
    """Real uvicorn serving the app on a spare port, in the test loop (shares app.state and DB)."""
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="off", log_level="warning")
    )
    task = asyncio.create_task(server.serve())
    for _ in range(1000):
        if server.started:
            break
        await asyncio.sleep(0.01)
    else:
        raise RuntimeError("uvicorn test server did not start")
    yield f"ws://127.0.0.1:{port}"
    server.should_exit = True
    await task


@pytest_asyncio.fixture
async def http():
    """Fresh HTTP client per identity so cookies never leak between staff and guests."""

    async def make() -> AsyncClient:
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    return make


@pytest_asyncio.fixture
async def staff_users(db) -> dict[str, User]:
    users = {
        "specialist": User(
            email="marco@arbiter.test",
            name="Marco",
            role=Role.specialist,
            team="guest_comms",
            password_hash=hash_password(PASSWORD),
        ),
        "manager": User(
            email="mira@arbiter.test",
            name="Mira",
            role=Role.manager,
            team="property_management",
            password_hash=hash_password(PASSWORD),
        ),
        "field": User(
            email="tomasz@arbiter.test", name="Tomasz", role=Role.field, team="maintenance"
        ),
    }
    db.add_all(users.values())
    await db.commit()
    return users


RSV_A = "rsv-3eeb36b503f1"
RSV_B = "rsv-7d4f21c4d58c"


@pytest_asyncio.fixture
async def arbio(db) -> None:
    """Imports the mock directory; RSV_A and RSV_B are two live reservations."""
    await import_arbio(db, load_arbio("data/arbio"))
    await db.commit()


@pytest.fixture
def llm() -> FakeLLM:
    return app.state.llm
