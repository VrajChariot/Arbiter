from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from pydantic import BaseModel

from app.adapters.clock import SystemClock
from app.adapters.gemini.decision import GeminiDecisionClassifier
from app.adapters.gemini.flash_classifier import FallbackClassifier, FlashClassifier
from app.adapters.gemini.llm import GeminiLLM
from app.adapters.mail.notifier import MailpitNotifier
from app.adapters.playbook.yaml_provider import YamlPlaybookProvider
from app.adapters.tavily.lookup import TavilyWebLookup
from app.api import auth, guest, guest_auth, notifications, playbook, tickets, unit_holds, ws
from app.auth.ratelimit import (
    GUEST_MESSAGE_WINDOW_S,
    GUEST_MESSAGES,
    LOGIN_ATTEMPTS,
    LOGIN_WINDOW_S,
    RateLimiter,
)
from app.config import get_settings
from app.realtime.hub import Hub


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    hub = Hub()
    app.state.hub = hub
    app.state.clock = SystemClock()
    app.state.login_limiter = RateLimiter(LOGIN_ATTEMPTS, LOGIN_WINDOW_S)
    app.state.guest_message_limiter = RateLimiter(GUEST_MESSAGES, GUEST_MESSAGE_WINDOW_S)
    settings = get_settings()
    path = Path(settings.playbook_path)
    app.state.playbook = YamlPlaybookProvider(path if path.is_absolute() else BE_ROOT / path)
    app.state.llm = GeminiLLM(
        api_key=settings.gemini_api_key,
        models={
            "lite": settings.gemini_lite_model,
            "fast": settings.gemini_fast_model,
            "strong": settings.gemini_strong_model,
        },
    )
    app.state.classifier = FallbackClassifier(
        GeminiDecisionClassifier(
            api_key=settings.gemini_api_key, model=settings.decision_model
        ),
        FlashClassifier(app.state.llm),
    )
    app.state.web_lookup = TavilyWebLookup(api_key=settings.tavily_api_key)
    app.state.notifier = MailpitNotifier(
        hub=hub,
        smtp_host=settings.smtp_host,
        smtp_port=settings.smtp_port,
        mail_from=settings.mail_from,
    )
    yield


BE_ROOT = Path(__file__).resolve().parent.parent

app = FastAPI(title="Arbiter API", lifespan=lifespan)
app.include_router(auth.router)
app.include_router(guest_auth.router)
app.include_router(playbook.router)
app.include_router(guest.router)
app.include_router(tickets.router)
app.include_router(notifications.router)
app.include_router(unit_holds.router)
app.include_router(ws.router)


class Health(BaseModel):
    status: str


@app.get("/api/health", operation_id="health")
def health() -> Health:
    return Health(status="ok")
