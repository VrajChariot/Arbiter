from dataclasses import dataclass
from datetime import datetime

import httpx

GRADIUM_TOKEN_URL = "https://api.gradium.ai/api/api-keys/token"


class VoiceUnavailable(Exception):
    """Gradium could not issue a token. Callers map this to a 502 with a guest-safe message."""


@dataclass(frozen=True)
class VoiceToken:
    token: str
    expires_at: datetime


async def fetch_voice_token(
    api_key: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> VoiceToken:
    """Short-lived Gradium token for browser STT/TTS sockets. Never log the result."""
    if not api_key:
        raise VoiceUnavailable("GRADIUM_API_KEY is not set")
    try:
        async with httpx.AsyncClient(timeout=10, transport=transport) as http:
            response = await http.get(GRADIUM_TOKEN_URL, headers={"x-api-key": api_key})
            response.raise_for_status()
            body = response.json()
            return VoiceToken(
                token=str(body["token"]),
                expires_at=datetime.fromisoformat(str(body["expires_at"])),
            )
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise VoiceUnavailable(f"Gradium token request failed: {type(exc).__name__}") from None
