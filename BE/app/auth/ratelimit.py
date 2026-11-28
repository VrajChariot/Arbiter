"""In-process sliding-window rate limiter. One uvicorn worker only, like the realtime hub."""

import math
import time
from collections import deque
from collections.abc import Callable, Hashable

SWEEP_EVERY = 1024


class RateLimited(Exception):
    def __init__(self, retry_after_s: int) -> None:
        super().__init__(f"rate limited, retry after {retry_after_s}s")
        self.retry_after_s = retry_after_s


class RateLimiter:
    """Allows `limit` hits per `window_s` seconds for each key; a rejected hit is not recorded."""

    def __init__(
        self, limit: int, window_s: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._limit = limit
        self._window_s = window_s
        self._clock = clock
        self._hits: dict[Hashable, deque[float]] = {}
        self._calls = 0

    def hit(self, key: Hashable) -> None:
        """Records one hit for `key`. Raises RateLimited with the seconds until a slot frees."""
        now = self._clock()
        self._calls += 1
        if self._calls % SWEEP_EVERY == 0:
            self._sweep(now)
        hits = self._hits.setdefault(key, deque())
        self._expire(hits, now)
        if len(hits) >= self._limit:
            retry_after = hits[0] + self._window_s - now
            raise RateLimited(max(1, math.ceil(retry_after)))
        hits.append(now)

    def _expire(self, hits: deque[float], now: float) -> None:
        while hits and now - hits[0] >= self._window_s:
            hits.popleft()

    def _sweep(self, now: float) -> None:
        for key in list(self._hits):
            hits = self._hits[key]
            self._expire(hits, now)
            if not hits:
                del self._hits[key]


LOGIN_ATTEMPTS = 10
LOGIN_WINDOW_S = 5 * 60
GUEST_MESSAGES = 10
GUEST_MESSAGE_WINDOW_S = 60
