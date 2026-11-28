"""Server-side second-factor challenges. In-process, like the rate limiter: one uvicorn worker.

A challenge is created only after the password checked out, is bound to that user id,
expires after `ttl_s`, allows `max_attempts` code checks, and is single-use on success.
"""

import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import UUID

CHALLENGE_TTL_S = 5 * 60
CHALLENGE_MAX_ATTEMPTS = 5


@dataclass
class Challenge:
    id: str
    user_id: UUID
    provider_id: str
    expires_at: float
    attempts: int = field(default=0)


class ChallengeStore:
    def __init__(
        self,
        *,
        ttl_s: float = CHALLENGE_TTL_S,
        max_attempts: int = CHALLENGE_MAX_ATTEMPTS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_s = ttl_s
        self.max_attempts = max_attempts
        self._clock = clock
        self._items: dict[str, Challenge] = {}

    def create(self, user_id: UUID, provider_id: str) -> Challenge:
        self._sweep()
        challenge = Challenge(
            id=secrets.token_urlsafe(32),
            user_id=user_id,
            provider_id=provider_id,
            expires_at=self._clock() + self._ttl_s,
        )
        self._items[challenge.id] = challenge
        return challenge

    def get(self, challenge_id: str) -> Challenge | None:
        """The live challenge, or None if unknown, expired or used up (expired ones are dropped)."""
        challenge = self._items.get(challenge_id)
        if challenge is None:
            return None
        if self._clock() >= challenge.expires_at or challenge.attempts >= self.max_attempts:
            self._items.pop(challenge_id, None)
            return None
        return challenge

    def discard(self, challenge_id: str) -> None:
        self._items.pop(challenge_id, None)

    def _sweep(self) -> None:
        now = self._clock()
        for key in [k for k, c in self._items.items() if now >= c.expires_at]:
            del self._items[key]
