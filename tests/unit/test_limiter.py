"""Rate limiter, header parsing, back-off and circuit breaker, on a fake clock."""
import random
from email.utils import formatdate

import pytest

from necromancer.agents.ratelimit import (
    CircuitBreaker,
    RateLimiter,
    backoff_delay,
    parse_duration,
    parse_rate_headers,
    parse_reset,
    parse_retry_after,
)


class FakeClock:
    """Monotonic and wall time that only move when someone sleeps."""

    def __init__(self, start: float = 1000.0, wall: float = 1_800_000_000.0):
        self.t = start
        self.wall_t = wall
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    def wall(self) -> float:
        return self.wall_t + (self.t - 1000.0)

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds

    def advance(self, seconds: float) -> None:
        self.t += seconds


# -- parsing ------------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("1s", 1.0), ("6m0s", 360.0), ("2m59.56s", 179.56), ("120ms", 0.12), ("20", 20.0),
    ("7.66", 7.66), ("1h2m3s", 3723.0), ("37s", 37.0), (" 5 ", 5.0), (3, 3.0),
])
def test_parse_duration(text, expected):
    assert parse_duration(text) == pytest.approx(expected)


@pytest.mark.parametrize("text", [None, "", "soon", "5 minutes", "1x"])
def test_parse_duration_rejects_nonsense(text):
    assert parse_duration(text) is None


def test_parse_reset_epoch_seconds_and_millis():
    wall = 1_800_000_000.0
    assert parse_reset(str(wall + 30), wall) == pytest.approx(30)
    assert parse_reset(str(int((wall + 12) * 1000)), wall) == pytest.approx(12)
    assert parse_reset("2m", wall) == 120


def test_parse_retry_after_seconds_and_http_date():
    wall = 1_800_000_000.0
    assert parse_retry_after("12", wall) == 12
    assert parse_retry_after(formatdate(wall + 90, usegmt=True), wall) == pytest.approx(90, abs=1)
    assert parse_retry_after("garbage", wall) is None
    assert parse_retry_after(None, wall) is None


def test_parse_groq_style_headers():
    info = parse_rate_headers({
        "x-ratelimit-limit-requests": "14400",
        "x-ratelimit-remaining-requests": "14370",
        "x-ratelimit-reset-requests": "2m59.56s",
        "x-ratelimit-limit-tokens": "8000",
        "x-ratelimit-remaining-tokens": "7600",
        "x-ratelimit-reset-tokens": "3s",
        "content-type": "application/json",
    }, wall_now=0)
    req = info.budgets[("requests", "")]
    tok = info.budgets[("tokens", "")]
    assert (req.remaining, req.limit, req.reset_in) == (14370, 14400, pytest.approx(179.56))
    assert (tok.remaining, tok.limit, tok.reset_in) == (7600, 8000, 3)
    assert info.retry_after is None


def test_parse_windowed_and_bare_headers():
    wall = 1_800_000_000.0
    info = parse_rate_headers({
        "X-RateLimit-Remaining-Tokens-Minute": "500",
        "x-ratelimit-reset-tokens-minute": "12.5",
        "X-RateLimit-Remaining": "3",
        "X-RateLimit-Reset": str(int((wall + 20) * 1000)),
        "retry-after-ms": "1500",
    }, wall_now=wall)
    assert info.budgets[("tokens", "minute")].remaining == 500
    assert info.budgets[("tokens", "minute")].reset_in == 12.5
    assert info.budgets[("requests", "")].remaining == 3
    assert info.budgets[("requests", "")].reset_in == pytest.approx(20)
    assert info.retry_after == 1.5


# -- local windows --------------------------------------------------------------

async def test_rpm_window_waits_for_oldest_call():
    clock = FakeClock()
    lim = RateLimiter("x", rpm=2, clock=clock)
    await lim.acquire()
    clock.advance(10)
    await lim.acquire()
    assert clock.sleeps == []
    await lim.acquire()
    # The first call was at t=1000; the window frees at 1060, we are at 1010.
    assert clock.sleeps == [pytest.approx(50)]


async def test_tpm_paces_by_tokens_not_time():
    clock = FakeClock()
    lim = RateLimiter("x", tpm=1000, clock=clock)
    await lim.acquire(600)
    clock.advance(5)
    assert lim.wait_time(300) == 0          # 900 of 1000
    assert lim.wait_time(600) == pytest.approx(55)
    await lim.acquire(600)
    assert clock.sleeps == [pytest.approx(55)]


async def test_settle_replaces_the_estimate_with_real_usage():
    clock = FakeClock()
    lim = RateLimiter("x", tpm=1000, clock=clock)
    ticket = await lim.acquire(900)
    assert lim.wait_time(500) > 0
    lim.settle(ticket, used_tokens=200)
    assert lim.wait_time(500) == 0


async def test_call_bigger_than_budget_waits_for_empty_window():
    clock = FakeClock()
    lim = RateLimiter("x", tpm=1000, clock=clock)
    await lim.acquire(100)
    assert lim.wait_time(5000) == pytest.approx(60)
    clock.advance(60)
    assert lim.wait_time(5000) == 0


async def test_min_interval_and_daily_cap():
    clock = FakeClock()
    lim = RateLimiter("x", min_interval=2.0, rpd=2, clock=clock)
    await lim.acquire()
    await lim.acquire()
    assert clock.sleeps == [pytest.approx(2.0)]
    assert lim.wait_time() == pytest.approx(86400 - 2.0)


# -- header budgets ---------------------------------------------------------------

async def test_header_token_budget_waits_only_for_the_share_needed():
    clock = FakeClock()
    lim = RateLimiter("groq", clock=clock)
    # 100 left of 8000, full again in 7.9s: refills at 1000 tokens a second.
    lim.update_from_headers({
        "x-ratelimit-remaining-tokens": "100",
        "x-ratelimit-limit-tokens": "8000",
        "x-ratelimit-reset-tokens": "7.9s",
    })
    assert lim.wait_time(600) == pytest.approx(0.5)
    await lim.acquire(600)
    assert clock.sleeps == [pytest.approx(0.5)]
    # The bucket is empty again after that call; 50 more tokens take 0.05s.
    assert lim.wait_time(50) == pytest.approx(0.05)


async def test_header_request_budget_without_limit_waits_for_reset():
    clock = FakeClock()
    lim = RateLimiter("nim", clock=clock)
    lim.update_from_headers({"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "30s"})
    assert lim.wait_time() == pytest.approx(30)
    clock.advance(30)
    # The budget has reset; we forget it until the next answer.
    assert lim.wait_time() == 0
    assert lim.snapshot()["header_budgets"] == {}


async def test_reserved_calls_spend_the_header_budget():
    clock = FakeClock()
    lim = RateLimiter("nim", clock=clock)
    lim.update_from_headers({"x-ratelimit-remaining-requests": "1", "x-ratelimit-reset-requests": "20s"})
    await lim.acquire()
    assert lim.wait_time() == pytest.approx(20)


async def test_retry_after_header_blocks_calls():
    clock = FakeClock()
    lim = RateLimiter("x", clock=clock)
    lim.update_from_headers({"Retry-After": "12"})
    await lim.acquire()
    assert clock.sleeps == [pytest.approx(12)]


async def test_block_for_takes_the_longer_block():
    clock = FakeClock()
    lim = RateLimiter("x", clock=clock)
    lim.block_for(10)
    lim.block_for(3)
    assert lim.wait_time() == pytest.approx(10)


# -- back-off and breaker -----------------------------------------------------------

def test_backoff_grows_with_jitter_and_respects_cap():
    rng = random.Random(7)
    for attempt in range(8):
        d = backoff_delay(attempt, base=2, cap=60, rng=rng)
        ceiling = min(60, 2 * 2 ** attempt)
        assert ceiling / 2 <= d <= ceiling
    assert backoff_delay(20, base=2, cap=60, rng=rng) <= 60


def test_breaker_parks_after_threshold_and_doubles():
    clock = FakeClock()
    br = CircuitBreaker(threshold=3, cooldown=10, max_cooldown=25, clock=clock)
    assert not br.failure("a")
    assert not br.failure("b")
    assert br.failure("c")
    assert not br.available()
    assert br.remaining() == pytest.approx(10)
    clock.advance(10)
    assert br.available()
    # Half-open: one more failure parks it again, for twice as long.
    assert br.failure("d")
    assert br.remaining() == pytest.approx(20)
    clock.advance(20)
    br.failure("e")
    assert br.remaining() == pytest.approx(25)   # capped


def test_breaker_success_resets():
    clock = FakeClock()
    br = CircuitBreaker(threshold=2, cooldown=10, clock=clock)
    br.failure()
    br.success()
    assert not br.failure()
    assert br.available()


def test_breaker_explicit_park():
    clock = FakeClock()
    br = CircuitBreaker(threshold=5, cooldown=10, clock=clock)
    br.park(3600, "key refused")
    assert br.remaining() == pytest.approx(3600)
    assert br.last_reason == "key refused"
