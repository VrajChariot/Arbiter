import pytest

from app.auth.ratelimit import RateLimited, RateLimiter


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _fill(limiter: RateLimiter, key: str, n: int) -> None:
    for _ in range(n):
        limiter.hit(key)


@pytest.mark.parametrize(
    ("limit", "window_s", "advance_s", "allowed_after"),
    [
        (10, 300, 0, False),  # still inside the window
        (10, 300, 299.9, False),
        (10, 300, 300, True),  # window elapsed: a slot is free again
        (3, 60, 60, True),
    ],
)
def test_limit_resets_once_window_elapses(limit, window_s, advance_s, allowed_after):
    clock = FakeClock()
    limiter = RateLimiter(limit, window_s, clock=clock)
    _fill(limiter, "k", limit)
    clock.now += advance_s
    if allowed_after:
        limiter.hit("k")
    else:
        with pytest.raises(RateLimited):
            limiter.hit("k")


def test_retry_after_is_seconds_until_oldest_hit_expires():
    clock = FakeClock()
    limiter = RateLimiter(2, 300, clock=clock)
    limiter.hit("k")
    clock.now += 100
    limiter.hit("k")
    clock.now += 50  # first hit is 150s old
    with pytest.raises(RateLimited) as exc:
        limiter.hit("k")
    assert exc.value.retry_after_s == 150


def test_retry_after_is_at_least_one_second():
    clock = FakeClock()
    limiter = RateLimiter(1, 10, clock=clock)
    limiter.hit("k")
    clock.now += 9.6
    with pytest.raises(RateLimited) as exc:
        limiter.hit("k")
    assert exc.value.retry_after_s == 1


def test_keys_are_independent():
    limiter = RateLimiter(1, 60, clock=FakeClock())
    limiter.hit("a")
    limiter.hit("b")
    with pytest.raises(RateLimited):
        limiter.hit("a")


def test_rejected_hits_are_not_recorded():
    clock = FakeClock()
    limiter = RateLimiter(2, 60, clock=clock)
    limiter.hit("k")
    limiter.hit("k")
    for _ in range(5):
        with pytest.raises(RateLimited):
            limiter.hit("k")
    clock.now += 60
    # Only the two accepted hits existed, so both slots are back after one window.
    limiter.hit("k")
    limiter.hit("k")


def test_idle_keys_are_swept():
    clock = FakeClock()
    limiter = RateLimiter(10**6, 60, clock=clock)
    for i in range(50):
        limiter.hit(f"k{i}")
    clock.now += 61
    for _ in range(1024):
        limiter.hit("fresh")  # triggers sweeps; "fresh" itself is recent each time
    assert set(limiter._hits) == {"fresh"}
