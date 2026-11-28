"""Proof against a real uvicorn process (not the in-process ASGI transport)."""

import asyncio
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from app.adapters.db.models import User
from app.auth import sessions
from app.auth.cookies import STAFF_COOKIE
from app.auth.passwords import hash_password
from app.domain.auth import Role
from tests.realtime.conftest import PASSWORD

BE_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def uvicorn_process():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=BE_ROOT,
        env=os.environ.copy(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    deadline = time.monotonic() + 30
    while True:
        try:
            if httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        if proc.poll() is not None or time.monotonic() > deadline:
            proc.kill()
            output = proc.stdout.read() if proc.stdout else ""
            raise RuntimeError(f"uvicorn did not start:\n{output}")
        time.sleep(0.2)
    yield port
    proc.terminate()
    proc.wait(timeout=10)


async def test_unauthenticated_socket_gets_4401_from_real_server(uvicorn_process):
    ws = await connect(f"ws://127.0.0.1:{uvicorn_process}/api/ws/staff")
    async with ws:
        with pytest.raises(ConnectionClosed) as exc:
            await asyncio.wait_for(ws.recv(), 5)
    assert exc.value.rcvd is not None and exc.value.rcvd.code == 4401


async def test_authenticated_socket_stays_open_on_real_server(uvicorn_process, session_factory):
    async with session_factory() as db:
        user = User(
            email="marco@arbiter.test",
            name="Marco",
            role=Role.specialist,
            team="guest_comms",
            password_hash=hash_password(PASSWORD),
        )
        db.add(user)
        await db.commit()
        raw, _ = await sessions.create_staff_session(db, user.id)
        await db.commit()

    base = f"http://127.0.0.1:{uvicorn_process}"
    async with httpx.AsyncClient(base_url=base) as http:
        r = await http.get("/api/auth/me", headers={"Cookie": f"{STAFF_COOKIE}={raw}"})
        assert r.status_code == 200

    ws = await connect(
        f"ws://127.0.0.1:{uvicorn_process}/api/ws/staff",
        additional_headers={"Cookie": f"{STAFF_COOKIE}={raw}"},
    )
    async with ws:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(ws.recv(), 1.0)
