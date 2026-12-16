"""Tiny in-memory per-key token bucket (integer arithmetic only)."""

from __future__ import annotations

import time

_MILLI = 1_000
_NS_PER_S = 1_000_000_000


class RateLimiter:
    """Allow ``rate_per_sec`` requests per key with bursts up to ``burst``.

    Tokens are stored in thousandths so everything stays integer. Memory is
    bounded: when more than ``max_keys`` keys are tracked, the least recently
    used half is forgotten.
    """

    def __init__(self, rate_per_sec: int, burst: int, max_keys: int = 10_000) -> None:
        """Configure the bucket."""
        self.rate = rate_per_sec
        self.capacity = burst * _MILLI
        self.max_keys = max_keys
        self._buckets: dict[str, tuple[int, int]] = {}  # key -> (tokens_milli, last_ns)

    def allow(self, key: str) -> bool:
        """Consume one token for ``key``; False if the bucket is empty."""
        now = time.monotonic_ns()
        tokens, last = self._buckets.pop(key, (self.capacity, now))
        tokens = min(self.capacity, tokens + (now - last) * self.rate * _MILLI // _NS_PER_S)
        allowed = tokens >= _MILLI
        if allowed:
            tokens -= _MILLI
        self._buckets[key] = (tokens, now)  # re-insert => dict order is LRU order
        if len(self._buckets) > self.max_keys:
            for k in list(self._buckets)[: self.max_keys // 2]:
                del self._buckets[k]
        return allowed
