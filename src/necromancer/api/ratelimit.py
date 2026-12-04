"""In-memory token buckets, one per visitor and bucket name.

Kept in the process: run one worker, or put a shared limiter in front.
"""
from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic, idle_seconds: float = 600):
        self._clock = clock
        self._idle = idle_seconds
        self._buckets: dict[tuple[str, str], tuple[float, float]] = {}  # key -> (tokens, last time)
        self._lock = threading.Lock()
        self._last_sweep = clock()

    def hit(self, bucket: str, key: str, per_minute: int) -> float:
        """Take one token. Returns 0 if allowed, else the seconds to wait."""
        if per_minute <= 0:
            return 0.0
        rate = per_minute / 60.0
        now = self._clock()
        with self._lock:
            tokens, last = self._buckets.get((bucket, key), (float(per_minute), now))
            tokens = min(float(per_minute), tokens + (now - last) * rate)
            if tokens >= 1.0:
                self._buckets[(bucket, key)] = (tokens - 1.0, now)
                wait = 0.0
            else:
                self._buckets[(bucket, key)] = (tokens, now)
                wait = (1.0 - tokens) / rate
            if now - self._last_sweep > self._idle:
                self._sweep(now)
        return wait

    def _sweep(self, now: float) -> None:
        self._last_sweep = now
        stale = [k for k, (_, last) in self._buckets.items() if now - last > self._idle]
        for k in stale:
            del self._buckets[k]

    @staticmethod
    def retry_after(wait: float) -> str:
        return str(max(1, math.ceil(wait)))

    def __len__(self) -> int:
        return len(self._buckets)
