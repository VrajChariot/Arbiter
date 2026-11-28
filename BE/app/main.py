from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from pydantic import BaseModel

from app.adapters.playbook.yaml_provider import YamlPlaybookProvider
from app.api import auth, guest_auth, playbook, ws
from app.config import get_settings
from app.realtime.hub import Hub


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    app.state.hub = Hub()
    path = Path(get_settings().playbook_path)
    app.state.playbook = YamlPlaybookProvider(path if path.is_absolute() else BE_ROOT / path)
    yield


BE_ROOT = Path(__file__).resolve().parent.parent

app = FastAPI(title="Arbiter API", lifespan=lifespan)
app.include_router(auth.router)
app.include_router(guest_auth.router)
app.include_router(playbook.router)
app.include_router(ws.router)


class Health(BaseModel):
    status: str


@app.get("/api/health", operation_id="health")
def health() -> Health:
    return Health(status="ok")
