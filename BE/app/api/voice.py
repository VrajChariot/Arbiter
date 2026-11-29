from fastapi import APIRouter, HTTPException

from app.adapters.db import chat_repo
from app.adapters.db.models import Call, Conversation
from app.adapters.gradium.voice import VoiceUnavailable, fetch_voice_token
from app.auth.deps import CurrentGuest, DbDep, StaffRead
from app.config import get_settings
from app.domain.calls import StaffVoiceTokenBody
from app.domain.enums import CallState
from app.domain.voice import VoiceTokenResult

router = APIRouter(prefix="/api/voice", tags=["voice"])

VOICE_UNAVAILABLE = "Voice is unavailable"


async def _issue(language_code: str) -> VoiceTokenResult:
    settings = get_settings()
    language = "de" if language_code == "de" else "en"
    voice_id = settings.gradium_voice_id_de if language == "de" else settings.gradium_voice_id_en
    try:
        issued = await fetch_voice_token(settings.gradium_api_key)
    except VoiceUnavailable:
        raise HTTPException(status_code=502, detail=VOICE_UNAVAILABLE) from None
    return VoiceTokenResult(
        token=issued.token, expires_at=issued.expires_at, voice_id=voice_id, language=language
    )


@router.post("/token", operation_id="voiceToken")
async def voice_token(guest: CurrentGuest, db: DbDep) -> VoiceTokenResult:
    ctx = await chat_repo.reservation_context(db, guest.reservation_id)
    return await _issue(ctx.language)


@router.post("/staff-token", operation_id="staffVoiceToken")
async def staff_voice_token(
    body: StaffVoiceTokenBody, me: StaffRead, db: DbDep
) -> VoiceTokenResult:
    call = await db.get(Call, body.call_id)
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")
    if call.claimed_by_user_id != me.id:
        raise HTTPException(status_code=403, detail="Only the person on this call can do that")
    if call.state != CallState.human:
        raise HTTPException(status_code=409, detail="This call is not with a person")
    conversation = await db.get(Conversation, call.conversation_id)
    assert conversation is not None
    ctx = await chat_repo.reservation_context(db, conversation.reservation_id)
    return await _issue(ctx.language)
