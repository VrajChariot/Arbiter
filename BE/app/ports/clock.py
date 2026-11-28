from datetime import datetime
from typing import Protocol


class Clock(Protocol):
    """Source of "now" for every time-dependent path. Always tz-aware (UTC)."""

    def now(self) -> datetime: ...
