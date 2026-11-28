from fastapi import APIRouter, HTTPException

from app.adapters.db import chat_repo
from app.adapters.gradium.voice import VoiceUnavailable, fetch_voice_token
from app.auth.deps import CurrentGuest, DbDep
from app.config import get_settings
from app.domain.voice import VoiceTokenResult

router = APIRouter(prefix="/api/voice", tags=["voice"])

VOICE_UNAVAILABLE = "Voice is unavailable"


@router.post("/token", operation_id="voiceToken")
async def voice_token(guest: CurrentGuest, db: DbDep) -> VoiceTokenResult:
    settings = get_settings()
    ctx = await chat_repo.reservation_context(db, guest.reservation_id)
    language = "de" if ctx.language == "de" else "en"
    voice_id = settings.gradium_voice_id_de if language == "de" else settings.gradium_voice_id_en
    try:
        issued = await fetch_voice_token(settings.gradium_api_key)
    except VoiceUnavailable:
        raise HTTPException(status_code=502, detail=VOICE_UNAVAILABLE) from None
    return VoiceTokenResult(
        token=issued.token, expires_at=issued.expires_at, voice_id=voice_id, language=language
    )
