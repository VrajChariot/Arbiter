import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from pydantic import BaseModel

from app.adapters.clock import SimulatedClock, SystemClock
from app.adapters.gemini.decision import GeminiDecisionClassifier
from app.adapters.gemini.flash_classifier import FallbackClassifier, FlashClassifier
from app.adapters.gemini.llm import GeminiLLM
from app.adapters.mail.notifier import MailpitNotifier
from app.adapters.playbook.yaml_provider import YamlPlaybookProvider
from app.adapters.tavily.lookup import TavilyWebLookup
from app.adapters.vonage.verify import VonageVerify
from app.api import (
    agent_context,
    auth,
    call_summary,
    calls,
    demo,
    field,
    fix,
    guest,
    guest_auth,
    guest_booking,
    knowledge,
    metrics,
    notifications,
    outbound,
    playbook,
    staff,
    ticket_conversation,
    ticket_copilot,
    tickets,
    unit_holds,
    units,
    voice,
    ws,
)
from app.api.demo import DemoState
from app.auth.challenges import ChallengeStore
from app.auth.ratelimit import (
    GUEST_MESSAGE_WINDOW_S,
    GUEST_MESSAGES,
    LOGIN_ATTEMPTS,
    LOGIN_WINDOW_S,
    RateLimiter,
)
from app.config import get_settings
from app.realtime.hub import Hub
from app.runtime.call_ringer import run_call_ringer
from app.runtime.scheduler import run_scheduler
from app.security.headers import SecurityHeadersMiddleware
from app.use_cases.replay import snapshot_at


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    hub = Hub()
    app.state.hub = hub
    settings = get_settings()
    app.state.clock = SimulatedClock(snapshot_at()) if settings.demo_mode else SystemClock()
    app.state.login_limiter = RateLimiter(LOGIN_ATTEMPTS, LOGIN_WINDOW_S)
    app.state.guest_message_limiter = RateLimiter(GUEST_MESSAGES, GUEST_MESSAGE_WINDOW_S)
    app.state.challenges = ChallengeStore()
    app.state.second_factor = (
        VonageVerify(
            api_key=settings.vonage_api_key,
            api_secret=settings.vonage_api_secret,
            brand=settings.vonage_brand,
        )
        if settings.two_factor_provider == "vonage"
        else None
    )
    app.state.demo = DemoState() if settings.demo_mode else None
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
        GeminiDecisionClassifier(api_key=settings.gemini_api_key, model=settings.decision_model),
        FlashClassifier(app.state.llm),
    )
    app.state.web_lookup = TavilyWebLookup(api_key=settings.tavily_api_key)
    app.state.notifier = MailpitNotifier(
        hub=hub,
        smtp_host=settings.smtp_host,
        smtp_port=settings.smtp_port,
        mail_from=settings.mail_from,
    )
    scheduler = None
    call_ringer = None
    if settings.call_ring_tick_s > 0:
        call_ringer = asyncio.create_task(
            run_call_ringer(app, interval_s=settings.call_ring_tick_s)
        )
    if settings.scheduler_tick_s > 0:
        scheduler = asyncio.create_task(run_scheduler(app, interval_s=settings.scheduler_tick_s))
    yield
    if scheduler is not None:
        scheduler.cancel()
    if call_ringer is not None:
        call_ringer.cancel()
    if isinstance(app.state.second_factor, VonageVerify):
        await app.state.second_factor.aclose()


BE_ROOT = Path(__file__).resolve().parent.parent

app = FastAPI(title="Arbiter API", lifespan=lifespan)
app.add_middleware(SecurityHeadersMiddleware)
app.include_router(auth.router)
app.include_router(guest_auth.router)
app.include_router(playbook.router)
app.include_router(guest_booking.router)
app.include_router(guest.router)
app.include_router(tickets.router)
app.include_router(field.router)
app.include_router(calls.router)
app.include_router(call_summary.router)
app.include_router(staff.router)
app.include_router(notifications.router)
app.include_router(unit_holds.router)
app.include_router(units.router)
app.include_router(outbound.router)
app.include_router(metrics.router)
app.include_router(ws.router)
app.include_router(demo.router)
app.include_router(voice.router)
app.include_router(ticket_conversation.router)
app.include_router(ticket_copilot.router)
app.include_router(agent_context.router)
app.include_router(knowledge.router)
app.include_router(fix.router)


class Health(BaseModel):
    status: str


@app.get("/api/health", operation_id="health")
def health() -> Health:
    return Health(status="ok")
