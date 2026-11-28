from typing import Protocol


class SecondFactor(Protocol):
    """Sends a one-time code to a phone and checks it. Returns the provider's challenge id."""

    async def start(self, phone: str) -> str: ...

    async def check(self, challenge_id: str, code: str) -> bool: ...
