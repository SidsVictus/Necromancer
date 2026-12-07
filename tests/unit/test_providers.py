"""Provider layer against httpx.MockTransport: no request leaves the machine."""
import json

import httpx
import pytest

from necromancer.agents.gemini_provider import GeminiProvider
from necromancer.agents.providers import (
    AUTH_PARK_SECONDS,
    AllProvidersParked,
    Env,
    NoProviderAvailable,
    OpenAICompatProvider,
    ProviderChain,
    ProviderConfigError,
    ProviderError,
    build_chain,
    load_provider_config,
    parse_model_option,
    plan_chain,
    provider_names,
)


class FakeClock:
    def __init__(self):
        self.t = 1000.0
        self.sleeps: list[float] = []

    def now(self):
        return self.t

    def wall(self):
        return 1_800_000_000.0 + self.t

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds


def ok_body(text='{"verdict": "ELIGIBLE", "status": "COMPLETE"}', tokens=123):
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}],
            "usage": {"total_tokens": tokens}}


def make_openai(name="alpha", handler=None, clock=None, **cfg):
    env = {f"ARCHIVIST_{name.upper()}_MODEL": f"{name}-model",
           f"ARCHIVIST_{name.upper()}_BASE_URL": f"https://{name}.test/v1",
           f"{name.upper()}_API_KEY": f"key-{name}"}
    env.update(cfg)
    config = load_provider_config(name, Env(env))
    return OpenAICompatProvider(config, transport=httpx.MockTransport(handler), clock=clock or FakeClock())


class Script:
    """A MockTransport handler that replays responses in order and keeps every request."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request):
        self.requests.append(request)
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, Exception):
            raise item
        return item


# -- configuration -----------------------------------------------------------------

def test_config_uses_presets_but_never_a_model():
    cfg = load_provider_config("groq", Env({"GROQ_API_KEY": "k"}))
    assert cfg.base_url == "https://api.groq.com/openai/v1"
    assert cfg.tpm == 8000
    assert cfg.model is None
    assert any("no model" in p for p in cfg.problems())


def test_config_new_endpoint_needs_no_code():
    env = Env({
        "ARCHIVIST_MYHOST_BASE_URL": "https://example.org/v1/",
        "ARCHIVIST_MYHOST_MODEL": "org/some-model",
        "MYHOST_API_KEY": "secret",
        "ARCHIVIST_MYHOST_TPM": "6000",
        "ARCHIVIST_RPM": "20",
        "ARCHIVIST_MYHOST_JSON_MODE": "true",
    })
    cfg = load_provider_config("myhost", env)
    assert cfg.kind == "openai"
    assert cfg.base_url == "https://example.org/v1"
    assert (cfg.model, cfg.tpm, cfg.rpm, cfg.json_mode) == ("org/some-model", 6000, 20, True)
    assert cfg.problems() == []
    assert "secret" not in repr(cfg)


def test_config_key_env_and_keyless_local_server():
    cfg = load_provider_config("nim", Env({"NVIDIA_API_KEY": "n", "ARCHIVIST_NIM_MODEL": "m"}))
    assert cfg.key_env == "NVIDIA_API_KEY" and cfg.has_key
    local = load_provider_config("local", Env({"ARCHIVIST_LOCAL_BASE_URL": "http://127.0.0.1:8080/v1",
                                               "ARCHIVIST_LOCAL_MODEL": "x", "ARCHIVIST_LOCAL_KEY_ENV": "none"}))
    assert local.problems() == []


def test_local_preset_needs_only_a_model():
    local = load_provider_config("local", Env({}), model="nemotron-bolt")
    assert local.problems() == []
    assert local.base_url == "http://127.0.0.1:8080/v1"
    assert not local.needs_key and local.rpm is None and local.timeout == 300.0


def test_config_old_single_provider_settings_still_work():
    cfg = load_provider_config("nim", Env({"ARCHIVIST_PROVIDER": "nim", "ARCHIVIST_MODEL": "a/b"}))
    assert cfg.model == "a/b" and cfg.model_source == "ARCHIVIST_MODEL"
    other = load_provider_config("groq", Env({"ARCHIVIST_PROVIDER": "nim", "ARCHIVIST_MODEL": "a/b"}))
    assert other.model is None


def test_provider_names_order_and_dedupe():
    assert provider_names("NIM, groq,nim", Env({})) == ["nim", "groq"]
    assert provider_names(None, Env({"ARCHIVIST_PROVIDERS": "gemini,nim"})) == ["gemini", "nim"]


def test_model_option_forms():
    assert parse_model_option("a/b", ["nim"]) == {"nim": "a/b"}
    assert parse_model_option("nim=a/b,groq=c", ["nim", "groq"]) == {"nim": "a/b", "groq": "c"}
    with pytest.raises(ProviderConfigError):
        parse_model_option("a/b", ["nim", "groq"])
    with pytest.raises(ProviderConfigError):
        parse_model_option("zzz=a", ["nim"])


def test_build_chain_skips_unusable_and_explains_when_none():
    env = Env({"ARCHIVIST_PROVIDERS": "nim,groq", "NVIDIA_API_KEY": "n", "GROQ_API_KEY": "g",
               "ARCHIVIST_GROQ_MODEL": "gm"})
    chain = build_chain(env=env, transport=httpx.MockTransport(lambda r: httpx.Response(200, json=ok_body())))
    assert [p.name for p in chain.providers] == ["groq"]
    with pytest.raises(ProviderConfigError) as err:
        build_chain(env=Env({"ARCHIVIST_PROVIDERS": "nim"}))
    assert "no model chosen" in str(err.value) and "no key" in str(err.value)
    assert len(plan_chain(None, None, env).describe()) == 2


# -- one provider --------------------------------------------------------------------

async def test_openai_request_shape_and_completion():
    script = Script(httpx.Response(200, json=ok_body(tokens=321),
                                   headers={"x-ratelimit-remaining-tokens": "7000",
                                            "x-ratelimit-reset-tokens": "5s"}))
    p = make_openai(handler=script)
    c = await p.complete("hello")
    req = script.requests[0]
    assert req.url == httpx.URL("https://alpha.test/v1/chat/completions")
    assert req.headers["authorization"] == "Bearer key-alpha"
    body = json.loads(req.content)
    assert body["model"] == "alpha-model" and body["messages"][0]["content"] == "hello"
    assert "response_format" not in body
    assert (c.provider, c.model, c.label, c.tokens) == ("alpha", "alpha-model", "alpha:alpha-model", 321)
    assert p.limiter.snapshot()["tokens_last_minute"] == 321
    assert p.limiter.snapshot()["header_budgets"]["tokens"] == pytest.approx(7000)
    await p.close()


async def test_429_honours_retry_after_then_succeeds():
    clock = FakeClock()
    script = Script(httpx.Response(429, headers={"retry-after": "7"}, text="slow down"),
                    httpx.Response(200, json=ok_body()))
    p = make_openai(handler=script, clock=clock)
    c = await p.complete("x")
    assert c.text.startswith("{")
    assert len(script.requests) == 2
    assert sum(clock.sleeps) == pytest.approx(7)
    await p.close()


async def test_groq_style_try_again_hint_in_body():
    clock = FakeClock()
    script = Script(httpx.Response(429, json={"error": {"message": "Rate limit reached. Please try again in 2m3.5s."}}),
                    httpx.Response(200, json=ok_body()))
    p = make_openai(handler=script, clock=clock)
    await p.complete("x")
    assert sum(clock.sleeps) == pytest.approx(123.5)
    await p.close()


async def test_5xx_and_timeouts_back_off_with_jitter():
    clock = FakeClock()
    script = Script(httpx.Response(503, text="overloaded"), httpx.ReadTimeout("slow"),
                    httpx.Response(200, json=ok_body()))
    p = make_openai(handler=script, clock=clock)
    await p.complete("x")
    assert len(script.requests) == 3
    assert len(clock.sleeps) == 2
    assert 1.0 <= clock.sleeps[0] <= 2.0      # base 2, attempt 0, jitter 50-100%
    assert 2.0 <= clock.sleeps[1] <= 4.0
    assert p.stats["failed"] == 2 and p.stats["ok"] == 1
    await p.close()


async def test_empty_answer_is_retried():
    clock = FakeClock()
    script = Script(httpx.Response(200, json={"choices": [{"message": {"content": None}, "finish_reason": "length"}]}),
                    httpx.Response(200, json=ok_body()))
    p = make_openai(handler=script, clock=clock)
    await p.complete("x")
    assert len(script.requests) == 2
    await p.close()


async def test_gives_up_after_max_tries():
    clock = FakeClock()
    script = Script(httpx.Response(500, text="boom"))
    p = make_openai(handler=script, clock=clock)
    chain = ProviderChain([p], max_tries=3, clock=clock)
    with pytest.raises(NoProviderAvailable) as err:
        await chain.complete("x")
    assert "HTTP 500" in str(err.value)
    assert len(script.requests) == 3
    await chain.close()


async def test_bad_request_is_not_retried_on_same_provider():
    script = Script(httpx.Response(400, text="context too long"))
    p = make_openai(handler=script)
    with pytest.raises(NoProviderAvailable):
        await p.complete("x")
    assert len(script.requests) == 1
    await p.close()


# -- the chain -----------------------------------------------------------------------

async def test_fallback_order_and_record_of_who_answered():
    clock = FakeClock()
    first = Script(httpx.Response(401, text="bad key"))
    second = Script(httpx.Response(200, json=ok_body()))
    a = make_openai("alpha", first, clock)
    b = make_openai("beta", second, clock)
    chain = ProviderChain([a, b], clock=clock)
    c = await chain.complete("x")
    assert c.label == "beta:beta-model"
    assert len(first.requests) == 1
    # alpha's key was refused: parked for the run, so the next call skips it.
    assert a.breaker.remaining() == pytest.approx(AUTH_PARK_SECONDS)
    await chain.complete("y")
    assert len(first.requests) == 1 and len(second.requests) == 2
    await chain.close()


async def test_breaker_parks_a_failing_provider_and_chain_moves_on():
    clock = FakeClock()
    bad = Script(httpx.Response(503, text="down"))
    good = Script(httpx.Response(200, json=ok_body()))
    a = make_openai("alpha", bad, clock, ARCHIVIST_BREAKER_FAILURES="2")
    b = make_openai("beta", good, clock)
    chain = ProviderChain([a, b], clock=clock, fallback_wait=0.0)
    for _ in range(4):
        await chain.complete("x")
        clock.t += 10   # long enough for alpha's back-off, shorter than its park
    # alpha failed twice and was parked; beta took every call.
    assert len(bad.requests) == 2
    assert not a.breaker.available()
    assert len(good.requests) == 4
    await chain.close()


async def test_out_of_budget_provider_hands_over_without_waiting():
    clock = FakeClock()
    first = Script(httpx.Response(200, json=ok_body()))
    second = Script(httpx.Response(200, json=ok_body()))
    a = make_openai("alpha", first, clock)
    b = make_openai("beta", second, clock)
    a.limiter.update_from_headers({"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "90s"})
    chain = ProviderChain([a, b], clock=clock, fallback_wait=5.0)
    c = await chain.complete("x")
    assert c.provider == "beta"
    assert clock.sleeps == []
    assert first.requests == []
    await chain.close()


async def test_all_busy_picks_the_one_free_soonest():
    clock = FakeClock()
    a = make_openai("alpha", Script(httpx.Response(200, json=ok_body())), clock)
    b = make_openai("beta", Script(httpx.Response(200, json=ok_body())), clock)
    a.limiter.block_for(40)
    b.limiter.block_for(15)
    chain = ProviderChain([a, b], clock=clock, fallback_wait=5.0)
    c = await chain.complete("x")
    assert c.provider == "beta"
    assert clock.sleeps == [pytest.approx(15)]
    await chain.close()


async def test_all_parked_for_long_raises_without_sending():
    clock = FakeClock()
    script = Script(httpx.Response(200, json=ok_body()))
    a = make_openai("alpha", script, clock)
    a.breaker.park(5000, "daily quota")
    chain = ProviderChain([a], clock=clock, max_wait=600)
    with pytest.raises(AllProvidersParked) as err:
        await chain.complete("x")
    assert err.value.wait == pytest.approx(5000)
    assert script.requests == []
    await chain.close()


async def test_short_park_is_waited_out():
    clock = FakeClock()
    script = Script(httpx.Response(200, json=ok_body()))
    a = make_openai("alpha", script, clock)
    a.breaker.park(30, "blip")
    chain = ProviderChain([a], clock=clock, max_wait=600)
    await chain.complete("x")
    assert clock.sleeps == [pytest.approx(30)]
    await chain.close()


# -- Gemini ------------------------------------------------------------------------

def make_gemini(handler, clock=None, **extra):
    env = {"ARCHIVIST_GEMINI_MODEL": "gem-model", "GEMINI_API_KEY": "gkey"}
    env.update(extra)
    cfg = load_provider_config("gemini", Env(env))
    return GeminiProvider(cfg, transport=httpx.MockTransport(handler), clock=clock or FakeClock())


async def test_gemini_key_in_header_not_url():
    body = {"candidates": [{"content": {"parts": [{"text": "thinking...", "thought": True},
                                                  {"text": '{"verdict": "INELIGIBLE"}'}]},
                            "finishReason": "STOP"}],
            "usageMetadata": {"totalTokenCount": 77}}
    script = Script(httpx.Response(200, json=body))
    p = make_gemini(script)
    c = await p.complete("prompt")
    req = script.requests[0]
    assert "key=" not in str(req.url) and "gkey" not in str(req.url)
    assert req.headers["x-goog-api-key"] == "gkey"
    assert req.url.path.endswith("/v1beta/models/gem-model:generateContent")
    assert json.loads(req.content)["contents"][0]["parts"][0]["text"] == "prompt"
    assert c.text == '{"verdict": "INELIGIBLE"}'
    assert (c.tokens, c.label) == (77, "gemini:gem-model")
    await p.close()


async def test_gemini_retry_delay_from_body():
    clock = FakeClock()
    err = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
         "violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "37s"}]}}
    ok = {"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}
    script = Script(httpx.Response(429, json=err), httpx.Response(200, json=ok))
    p = make_gemini(script, clock)
    await p.complete("x")
    assert sum(clock.sleeps) == pytest.approx(37)
    await p.close()


async def test_gemini_daily_quota_parks_provider():
    clock = FakeClock()
    err = {"error": {"code": 429, "details": [
        {"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]},
        {"retryDelay": "20s"}]}}
    p = make_gemini(Script(httpx.Response(429, json=err)), clock, ARCHIVIST_GEMINI_DAILY_PARK="7200")
    chain = ProviderChain([p], clock=clock, max_wait=600)
    with pytest.raises(NoProviderAvailable):
        await chain.complete("x")
    assert p.breaker.remaining() == pytest.approx(7200, abs=1)
    await chain.close()


async def test_gemini_blocked_prompt_is_not_retried():
    p = make_gemini(Script(httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})))
    with pytest.raises(ProviderError) as err:
        await p.complete_once("x")
    assert "blocked" in str(err.value) and err.value.retryable is False
    await p.close()
