"""A per-user limit on /ask, since every question can cost an LLM call.

A token bucket per user: `per_minute` questions at once, refilled evenly over a minute. It
lives in this process's memory, so each API process (or replica) counts on its own and a
restart resets it; a shared limit would need Redis or the gateway in front.
"""

import time
from collections.abc import Callable


class RateLimiter:
    def __init__(self, per_minute: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.capacity, self.rate, self.clock = float(per_minute), per_minute / 60, clock
        self._buckets: dict[str, tuple[float, float]] = {}  # key -> (tokens left, when counted)

    def wait(self, key: str) -> float:
        """Take one request for `key`: 0 if allowed, otherwise the seconds until one is."""
        now = self.clock()
        tokens, then = self._buckets.get(key, (self.capacity, now))
        tokens = min(self.capacity, tokens + (now - then) * self.rate)
        if tokens >= 1:
            self._buckets[key] = (tokens - 1, now)
            return 0.0
        self._buckets[key] = (tokens, now)
        return (1 - tokens) / self.rate
