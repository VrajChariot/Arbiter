from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class VoiceTokenResult(BaseModel):
    token: str
    expires_at: datetime
    voice_id: str
    language: Literal["en", "de"]
