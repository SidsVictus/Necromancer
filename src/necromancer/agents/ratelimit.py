"""Pacing and failure handling for LLM providers.

One ``RateLimiter`` per provider keeps two kinds of budget:

- limits we were told about in settings (requests a minute, tokens a minute,
  requests a day), counted over sliding windows;
- budgets the provider reports in its response headers
  (``x-ratelimit-remaining-tokens`` and friends), which are the truth when
  present and override our guesses.

Before each call it works out the shortest wait that keeps every budget
positive and sleeps exactly that long, so a free tier with a token cap is paced
by tokens and not by a fixed sleep. ``Retry-After`` always wins.

``CircuitBreaker`` parks a provider after repeated failures so a fallback
chain can move on instead of hammering an endpoint that is down.

The clock is injectable so the arithmetic can be tested without sleeping.
"""
from __future__ import annotations

import asyncio
import random
import re
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Mapping, Protocol


class Clock(Protocol):
    def now(self) -> float: ...
    def wall(self) -> float: ...
    async def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def now(self) -> float:
        return time.monotonic()

    def wall(self) -> float:
        return time.time()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


# ---------------------------------------------------------------------------
# Header parsing
# ---------------------------------------------------------------------------

_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(ms|us|µs|ns|h|m|s)")
_UNIT_SECONDS = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 1e-3, "us": 1e-6, "µs": 1e-6, "ns": 1e-9}


def parse_duration(value: str | float | int | None) -> float | None:
    """Seconds from "20", "7.66", "1s", "6m0s", "2m59.56s", "120ms", "37s"."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().lower()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    parts = _DURATION_PART.findall(text)
    if not parts or "".join(n + u for n, u in parts) != text:
        return None
    return sum(float(n) * _UNIT_SECONDS[u] for n, u in parts)


def parse_reset(value: str | None, wall_now: float) -> float | None:
    """Seconds until a budget resets. Accepts a duration or a unix timestamp
    (seconds or milliseconds, as OpenRouter sends)."""
    seconds = parse_duration(value)
    if seconds is None:
        return None
    if seconds > 1e12:          # epoch milliseconds
        return max(0.0, seconds / 1000.0 - wall_now)
    if seconds > 1e9:           # epoch seconds
        return max(0.0, seconds - wall_now)
    return max(0.0, seconds)


def parse_retry_after(value: str | None, wall_now: float) -> float | None:
    """``Retry-After`` is either seconds or an HTTP date."""
    if value is None or not str(value).strip():
        return None
    seconds = parse_duration(value)
    if seconds is not None:
        return max(0.0, seconds)
    try:
        when = parsedate_to_datetime(str(value))
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, when.timestamp() - wall_now)


_RATE_HEADER = re.compile(r"^(?:x-)?ratelimit-(limit|remaining|reset)(?:-(requests|tokens))?(?:-([a-z0-9-]+))?$")


@dataclass
class HeaderBudget:
    kind: str                    # "requests" or "tokens"
    window: str                  # "" or what the provider calls it ("day", "minute")
    remaining: float | None = None
    limit: float | None = None
    reset_in: float | None = None


@dataclass
class RateInfo:
    budgets: dict[tuple[str, str], HeaderBudget]
    retry_after: float | None = None


def parse_rate_headers(headers: Mapping[str, str], wall_now: float | None = None) -> RateInfo:
    """Read the rate-limit headers that OpenAI-style APIs send.

    Handles the OpenAI/Groq/NIM names (``x-ratelimit-remaining-tokens``),
    Cerebras's windowed names (``x-ratelimit-remaining-tokens-minute``),
    OpenRouter's bare ``x-ratelimit-remaining`` with an epoch reset, and
    ``retry-after`` / ``retry-after-ms``.
    """
    wall_now = time.time() if wall_now is None else wall_now
    budgets: dict[tuple[str, str], HeaderBudget] = {}
    retry_after = None
    for raw_name, raw_value in headers.items():
        name = raw_name.lower()
        if name == "retry-after":
            retry_after = parse_retry_after(raw_value, wall_now)
            continue
        if name == "retry-after-ms":
            try:
                retry_after = float(raw_value) / 1000.0
            except ValueError:
                pass
            continue
        m = _RATE_HEADER.match(name)
        if not m:
            continue
        field, kind, window = m.group(1), m.group(2) or "requests", m.group(3) or ""
        budget = budgets.setdefault((kind, window), HeaderBudget(kind, window))
        if field == "reset":
            budget.reset_in = parse_reset(raw_value, wall_now)
        else:
            try:
                number = float(raw_value)
            except ValueError:
                continue
            if field == "remaining":
                budget.remaining = number
            else:
                budget.limit = number
    return RateInfo(budgets=budgets, retry_after=retry_after)


# ---------------------------------------------------------------------------
# The limiter
# ---------------------------------------------------------------------------

@dataclass
class _LiveBudget:
    remaining: float             # as reported, minus what we reserved since
    reset_at: float | None       # when the provider says it is full again
    observed_at: float
    rate: float | None = None    # refill per second, when the bucket size is known

    def effective(self, now: float) -> float:
        """Remaining budget at ``now``. Buckets refill steadily, so when we
        know the refill rate we count what has come back since we looked."""
        if self.rate:
            return self.remaining + self.rate * max(0.0, now - self.observed_at)
        return self.remaining


@dataclass
class Ticket:
    """One reserved slot. ``settle`` swaps the token guess for the real count."""
    entry: list                  # [timestamp, tokens] inside the minute window


class RateLimiter:
    MINUTE = 60.0
    DAY = 86400.0

    def __init__(
        self,
        name: str = "",
        *,
        rpm: int | None = None,
        tpm: int | None = None,
        rpd: int | None = None,
        min_interval: float = 0.0,
        clock: Clock | None = None,
    ):
        self.name = name
        self.rpm = rpm or None
        self.tpm = tpm or None
        self.rpd = rpd or None
        self.min_interval = max(0.0, min_interval or 0.0)
        self.clock = clock or SystemClock()
        self._minute: deque[list] = deque()     # [t, tokens]
        self._day: deque[float] = deque()
        self._last_start: float | None = None
        self._blocked_until = 0.0
        self._budgets: dict[tuple[str, str], _LiveBudget] = {}
        self._lock: asyncio.Lock | None = None
        self.total_wait = 0.0

    # -- bookkeeping ------------------------------------------------------

    def _prune(self, now: float) -> None:
        while self._minute and self._minute[0][0] <= now - self.MINUTE:
            self._minute.popleft()
        while self._day and self._day[0] <= now - self.DAY:
            self._day.popleft()
        for key in [k for k, b in self._budgets.items() if b.reset_at is not None and b.reset_at <= now]:
            # The provider said this budget refills by now; forget it until
            # the next response tells us the new figure.
            del self._budgets[key]

    def wait_time(self, est_tokens: int = 0, now: float | None = None) -> float:
        """How long to wait before a call of ``est_tokens`` fits every budget."""
        now = self.clock.now() if now is None else now
        self._prune(now)
        waits = [self._blocked_until - now]

        if self.min_interval and self._last_start is not None:
            waits.append(self._last_start + self.min_interval - now)

        if self.rpm and len(self._minute) >= self.rpm:
            waits.append(self._minute[len(self._minute) - self.rpm][0] + self.MINUTE - now)

        if self.tpm and est_tokens:
            used = sum(e[1] for e in self._minute)
            # A single call bigger than the whole budget can only go once the
            # window is empty.
            need = min(est_tokens, self.tpm)
            excess = used + need - self.tpm
            if excess > 0:
                freed = 0.0
                for t, tokens in self._minute:
                    freed += tokens
                    if freed >= excess:
                        waits.append(t + self.MINUTE - now)
                        break

        if self.rpd and len(self._day) >= self.rpd:
            waits.append(self._day[len(self._day) - self.rpd] + self.DAY - now)

        for (kind, _window), b in self._budgets.items():
            need = 1.0 if kind == "requests" else float(est_tokens)
            have = b.effective(now)
            if need <= 0 or have + 1e-9 >= need or b.reset_at is None:
                continue
            wait = b.reset_at - now
            # Wait only for the share we need, not the full refill.
            if b.rate:
                wait = min(wait, (need - have) / b.rate)
            waits.append(wait)

        return max(0.0, max(waits))

    def _reserve(self, est_tokens: int, now: float) -> Ticket:
        entry = [now, max(0, int(est_tokens))]
        self._minute.append(entry)
        self._day.append(now)
        self._last_start = now
        for (kind, _w), b in self._budgets.items():
            b.remaining -= 1.0 if kind == "requests" else float(est_tokens)
        return Ticket(entry)

    # -- public -----------------------------------------------------------

    async def acquire(self, est_tokens: int = 0) -> Ticket:
        """Wait until a call fits, then reserve it."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            while True:
                now = self.clock.now()
                wait = self.wait_time(est_tokens, now)
                if wait <= 1e-6:
                    return self._reserve(est_tokens, now)
                self.total_wait += wait
                await self.clock.sleep(wait)

    def settle(self, ticket: Ticket | None, used_tokens: int | None = None,
               headers: Mapping[str, str] | None = None) -> RateInfo | None:
        """Record what a finished call really cost and what the provider said."""
        if ticket is not None and used_tokens is not None:
            ticket.entry[1] = max(0, int(used_tokens))
        if headers is None:
            return None
        return self.update_from_headers(headers)

    def update_from_headers(self, headers: Mapping[str, str]) -> RateInfo:
        now = self.clock.now()
        info = parse_rate_headers(headers, self.clock.wall())
        for key, hb in info.budgets.items():
            if hb.remaining is None:
                continue
            reset_at = now + hb.reset_in if hb.reset_in is not None else None
            rate = None
            if hb.limit and hb.reset_in and hb.limit > hb.remaining:
                rate = (hb.limit - hb.remaining) / hb.reset_in
            self._budgets[key] = _LiveBudget(
                remaining=hb.remaining, reset_at=reset_at, observed_at=now, rate=rate,
            )
        if info.retry_after is not None:
            self.block_for(info.retry_after)
        return info

    def block_for(self, seconds: float) -> None:
        """Send no call for ``seconds`` (Retry-After, back-off)."""
        self._blocked_until = max(self._blocked_until, self.clock.now() + max(0.0, seconds))

    def snapshot(self) -> dict:
        now = self.clock.now()
        self._prune(now)
        return {
            "calls_last_minute": len(self._minute),
            "tokens_last_minute": sum(e[1] for e in self._minute),
            "calls_last_day": len(self._day),
            "blocked_for": round(max(0.0, self._blocked_until - now), 2),
            "header_budgets": {f"{k}{'-' + w if w else ''}": round(b.effective(now), 1)
                               for (k, w), b in self._budgets.items()},
            "total_wait_s": round(self.total_wait, 1),
        }


# ---------------------------------------------------------------------------
# Back-off and circuit breaker
# ---------------------------------------------------------------------------

def backoff_delay(attempt: int, base: float = 2.0, cap: float = 60.0,
                  rng: random.Random | None = None) -> float:
    """Exponential back-off with jitter: somewhere between half and all of
    ``base * 2**attempt``, never more than ``cap``. The jitter stops several
    workers retrying in lock step."""
    rng = rng or random
    ceiling = min(cap, base * (2 ** max(0, attempt)))
    return ceiling * (0.5 + 0.5 * rng.random())


class CircuitBreaker:
    """Parks a provider after ``threshold`` failures in a row.

    The first park lasts ``cooldown`` seconds and each further one doubles,
    up to ``max_cooldown``. After a park one trial call is allowed; if it fails
    the provider is parked again at once.
    """

    def __init__(self, threshold: int = 5, cooldown: float = 60.0, max_cooldown: float = 1800.0,
                 clock: Clock | None = None):
        self.threshold = max(1, threshold)
        self.cooldown = cooldown
        self.max_cooldown = max_cooldown
        self.clock = clock or SystemClock()
        self.failures = 0
        self.trips = 0
        self.open_until = 0.0
        self.last_reason = ""

    def available(self) -> bool:
        return self.clock.now() >= self.open_until

    def remaining(self) -> float:
        return max(0.0, self.open_until - self.clock.now())

    def success(self) -> None:
        self.failures = 0
        self.trips = 0
        self.open_until = 0.0

    def failure(self, reason: str = "") -> bool:
        """Count a failure. Returns True when this one parked the provider."""
        self.failures += 1
        self.last_reason = reason or self.last_reason
        if self.failures >= self.threshold:
            self.park(None, reason)
            return True
        return False

    def park(self, seconds: float | None = None, reason: str = "") -> float:
        if seconds is None:
            seconds = min(self.max_cooldown, self.cooldown * (2 ** self.trips))
        self.trips += 1
        self.open_until = max(self.open_until, self.clock.now() + seconds)
        # One more failure after the park ends sends it straight back.
        self.failures = self.threshold - 1
        if reason:
            self.last_reason = reason
        return seconds
