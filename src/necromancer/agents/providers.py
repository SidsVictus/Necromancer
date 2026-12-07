"""The one way Necromancer talks to LLM providers.

Nothing here picks a model. Each provider in the chain is named
(``ARCHIVIST_PROVIDERS=nim,groq``) and configured from the environment, the
``.env`` file or command options:

    ARCHIVIST_<NAME>_MODEL         model id (required; no default anywhere)
    ARCHIVIST_<NAME>_BASE_URL      endpoint; known names have a preset
    ARCHIVIST_<NAME>_KIND          "openai" (default) or "gemini"
    ARCHIVIST_<NAME>_KEY_ENV       which variable holds the key (default <NAME>_API_KEY;
                                   "none" for a local server without auth)
    ARCHIVIST_<NAME>_RPM / _TPM / _RPD / _MIN_INTERVAL   pacing
    ARCHIVIST_<NAME>_MAX_TOKENS / _TEMPERATURE / _TIMEOUT / _JSON_MODE

Every option also has a chain-wide form without the name
(``ARCHIVIST_TPM``) that applies when the named one is missing. So a new
OpenAI-compatible endpoint needs only a name, a base URL, a model and a key:

    ARCHIVIST_PROVIDERS=myhost
    ARCHIVIST_MYHOST_BASE_URL=https://example.org/v1
    ARCHIVIST_MYHOST_MODEL=some/model
    MYHOST_API_KEY=...

The chain tries providers in order. A provider that is parked by its circuit
breaker, or whose rate budget would make us wait longer than
``ARCHIVIST_FALLBACK_WAIT`` seconds, hands the call to the next one.
"""
from __future__ import annotations

import os
import random
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Mapping

import httpx
from loguru import logger

from necromancer.agents.ratelimit import (
    CircuitBreaker,
    Clock,
    RateInfo,
    RateLimiter,
    SystemClock,
    backoff_delay,
    parse_duration,
)

# Where known services live and which variable holds their key. Pacing
# defaults are the free-tier limits recorded in the project docs; headers the
# provider sends replace them as soon as the first answer arrives, and every
# value can be overridden. No model is preset on purpose.
PRESETS: dict[str, dict] = {
    "nim": {"kind": "openai", "base_url": "https://integrate.api.nvidia.com/v1",
            "key_env": "NVIDIA_API_KEY", "rpm": 40},
    "groq": {"kind": "openai", "base_url": "https://api.groq.com/openai/v1",
             "key_env": "GROQ_API_KEY", "rpm": 30, "tpm": 8000},
    "cerebras": {"kind": "openai", "base_url": "https://api.cerebras.ai/v1",
                 "key_env": "CEREBRAS_API_KEY"},
    "openrouter": {"kind": "openai", "base_url": "https://openrouter.ai/api/v1",
                   "key_env": "OPENROUTER_API_KEY"},
    "gemini": {"kind": "gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta",
               "key_env": "GEMINI_API_KEY", "rpm": 10},
    # A llama.cpp server on this machine (tools/local/start_bolt.cmd). No key and no
    # rate limit: how many answers run at once is set by the server's slots.
    "local": {"kind": "openai", "base_url": "http://127.0.0.1:8080/v1", "key_env": "none",
              "timeout": 300.0},
}

# Bad key or unknown model: no point asking again during this run.
AUTH_PARK_SECONDS = 6 * 3600


# ---------------------------------------------------------------------------
# Settings lookup
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _dotenv_extras() -> dict[str, str]:
    """Keys in .env that ``Settings`` has no field for, read through the
    project's own settings class so .env handling stays in one place."""
    try:
        from pydantic_settings import SettingsConfigDict

        from necromancer.config import Settings

        class _WithExtras(Settings):
            model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="allow")

        extras = _WithExtras().model_extra or {}
        return {str(k).upper(): str(v) for k, v in extras.items() if v is not None}
    except Exception as exc:  # a broken .env must not stop a dry run
        logger.debug(f"could not read extra .env keys: {exc}")
        return {}


class Env:
    """Looks a name up in the process environment, then the project settings
    (only values someone actually set, never code defaults), then extra keys
    in .env. Tests pass a plain dict instead."""

    def __init__(self, mapping: Mapping[str, str] | None = None):
        self._mapping = mapping

    def get(self, name: str) -> str | None:
        if self._mapping is not None:
            value = self._mapping.get(name)
            return str(value) if value not in (None, "") else None
        value = os.environ.get(name)
        if value:
            return value
        from necromancer.config import settings

        attr = name.lower()
        if attr in settings.model_fields_set:
            value = getattr(settings, attr, None)
            if value not in (None, ""):
                return str(value)
        return _dotenv_extras().get(name) or None


def _num(text: str | None, cast=float):
    if text is None:
        return None
    try:
        return cast(text)
    except (TypeError, ValueError):
        return None


def _flag(text: str | None) -> bool | None:
    if text is None:
        return None
    return text.strip().lower() in ("1", "true", "yes", "on")


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

class ProviderConfigError(RuntimeError):
    """A provider cannot be built from the settings given."""


@dataclass
class ProviderConfig:
    name: str
    kind: str
    base_url: str | None
    model: str | None
    key_env: str
    api_key: str = field(default="", repr=False)
    model_source: str = ""
    rpm: int | None = None
    tpm: int | None = None
    rpd: int | None = None
    min_interval: float = 0.0
    max_tokens: int = 1024
    temperature: float = 0.1
    timeout: float = 60.0
    json_mode: bool = False
    output_tokens_est: int = 300
    breaker_failures: int = 5
    breaker_cooldown: float = 60.0
    daily_park: float = 3600.0

    @property
    def label(self) -> str:
        return f"{self.name}:{self.model or '?'}"

    @property
    def needs_key(self) -> bool:
        # A local server with no auth: ARCHIVIST_<NAME>_KEY_ENV=none
        return self.key_env.lower() != "none"

    @property
    def has_key(self) -> bool:
        return bool(self.api_key) or not self.needs_key

    def problems(self) -> list[str]:
        """What stops this provider from being used, in plain words."""
        out = []
        prefix = f"ARCHIVIST_{env_name(self.name)}_"
        if self.kind not in ("openai", "gemini"):
            out.append(f"unknown kind '{self.kind}' (set {prefix}KIND to openai or gemini)")
        if not self.base_url:
            out.append(f"no endpoint (set {prefix}BASE_URL)")
        if not self.model:
            out.append(f"no model chosen (set {prefix}MODEL or pass --model {self.name}=<model>)")
        if not self.has_key:
            out.append(f"no key (set {self.key_env})")
        return out


def env_name(name: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")


def provider_names(spec: str | None = None, env: Env | None = None) -> list[str]:
    """The chain, in order: ``spec``, else ARCHIVIST_PROVIDERS, else ARCHIVIST_PROVIDER."""
    env = env or Env()
    spec = spec or env.get("ARCHIVIST_PROVIDERS") or env.get("ARCHIVIST_PROVIDER") or ""
    if not spec and env._mapping is None:
        # The settings' default provider name. A name alone picks no model,
        # so the chain stays unusable until a model is set.
        from necromancer.config import settings

        spec = settings.archivist_provider or ""
    names = []
    for part in spec.split(","):
        part = part.strip().lower()
        if part and part not in names:
            names.append(part)
    return names


def load_provider_config(name: str, env: Env | None = None, model: str | None = None) -> ProviderConfig:
    env = env or Env()
    name = name.strip().lower()
    prefix = f"ARCHIVIST_{env_name(name)}_"
    preset = PRESETS.get(name, {})

    def opt(option: str) -> str | None:
        return env.get(prefix + option) or env.get("ARCHIVIST_" + option)

    key_env = env.get(prefix + "KEY_ENV") or preset.get("key_env") or f"{env_name(name)}_API_KEY"
    api_key = env.get(prefix + "API_KEY") or env.get(key_env) or ""

    model_source = ""
    if model:
        model_source = "command line"
    elif env.get(prefix + "MODEL"):
        model, model_source = env.get(prefix + "MODEL"), prefix + "MODEL"
    elif (env.get("ARCHIVIST_PROVIDER") or "").strip().lower() == name and env.get("ARCHIVIST_MODEL"):
        # The single-provider settings the project had before the chain.
        model, model_source = env.get("ARCHIVIST_MODEL"), "ARCHIVIST_MODEL"
    if model and model.startswith("models/"):
        model = model[len("models/"):]

    def pick(option: str, cast, default):
        value = _num(opt(option), cast)
        if value is None:
            value = preset.get(option.lower(), default)
        return value

    json_mode = _flag(opt("JSON_MODE"))
    return ProviderConfig(
        name=name,
        kind=(env.get(prefix + "KIND") or preset.get("kind") or "openai").lower(),
        base_url=(env.get(prefix + "BASE_URL") or preset.get("base_url") or "").rstrip("/") or None,
        model=model,
        key_env=key_env,
        api_key=api_key,
        model_source=model_source,
        rpm=pick("RPM", int, None),
        tpm=pick("TPM", int, None),
        rpd=pick("RPD", int, None),
        min_interval=pick("MIN_INTERVAL", float, 0.0),
        max_tokens=pick("MAX_TOKENS", int, 1024),
        temperature=pick("TEMPERATURE", float, 0.1),
        timeout=pick("TIMEOUT", float, 60.0),
        json_mode=bool(json_mode) if json_mode is not None else False,
        output_tokens_est=pick("OUTPUT_TOKENS_EST", int, 300),
        breaker_failures=pick("BREAKER_FAILURES", int, 5),
        breaker_cooldown=pick("BREAKER_COOLDOWN", float, 60.0),
        daily_park=pick("DAILY_PARK", float, 3600.0),
    )


def parse_model_option(value: str | None, names: list[str]) -> dict[str, str]:
    """``--model`` takes ``name=model`` pairs, or one bare model when the
    chain has a single provider."""
    if not value:
        return {}
    out: dict[str, str] = {}
    bare = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" in part:
            k, _, v = part.partition("=")
            out[k.strip().lower()] = v.strip()
        else:
            bare.append(part)
    if bare:
        if len(names) != 1 or len(bare) != 1:
            raise ProviderConfigError(
                "--model with several providers needs name=model pairs, e.g. --model nim=a/b,groq=c/d"
            )
        out[names[0]] = bare[0]
    unknown = set(out) - set(names)
    if unknown:
        raise ProviderConfigError(f"--model names providers not in the chain: {', '.join(sorted(unknown))}")
    return out


# ---------------------------------------------------------------------------
# Errors and answers
# ---------------------------------------------------------------------------

class ProviderError(Exception):
    """One call to one provider failed."""

    def __init__(self, provider: str, message: str, *, status: int | None = None,
                 retryable: bool = True, retry_after: float | None = None,
                 park_for: float | None = None):
        super().__init__(message)
        self.provider = provider
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after
        self.park_for = park_for

    def __str__(self) -> str:
        return f"{self.provider}: {self.args[0]}"


class NoProviderAvailable(Exception):
    """Every try for this call failed."""


class AllProvidersParked(NoProviderAvailable):
    """No provider can take a call for a long while (all parked or out of
    budget). Nothing was sent; the caller should stop, not count a failure."""

    def __init__(self, message: str, wait: float):
        super().__init__(message)
        self.wait = wait


@dataclass
class Completion:
    text: str
    provider: str
    model: str
    tokens: int | None = None
    finish_reason: str | None = None
    latency: float = 0.0

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------

class LLMProvider(ABC):
    """Anything that can turn a prompt into text."""

    name: str = "provider"
    model: str = "?"

    @property
    def label(self) -> str:
        return f"{self.name}:{self.model}"

    @abstractmethod
    async def complete(self, prompt: str) -> Completion: ...

    async def close(self) -> None:
        return None

    def get_stats(self) -> dict:
        return {}


_TRY_AGAIN = re.compile(r"try again in\s+((?:\d+(?:\.\d+)?(?:ms|h|m|s))+)", re.IGNORECASE)


class HTTPProvider(LLMProvider):
    """One HTTP endpoint with its own limiter and breaker. ``complete_once``
    makes exactly one paced call; retrying and fallback live in the chain."""

    def __init__(self, config: ProviderConfig, *, transport: httpx.AsyncBaseTransport | None = None,
                 clock: Clock | None = None):
        problems = [p for p in config.problems() if not p.startswith("no key")]
        if problems:
            raise ProviderConfigError(f"{config.name}: " + "; ".join(problems))
        self.config = config
        self.name = config.name
        self.model = config.model or "?"
        self.clock = clock or SystemClock()
        self.limiter = RateLimiter(config.name, rpm=config.rpm, tpm=config.tpm, rpd=config.rpd,
                                   min_interval=config.min_interval, clock=self.clock)
        self.breaker = CircuitBreaker(config.breaker_failures, config.breaker_cooldown, clock=self.clock)
        self.fail_streak = 0
        self.client = httpx.AsyncClient(base_url=config.base_url or "", timeout=config.timeout,
                                        transport=transport, headers=self._auth_headers())
        self.stats = {"calls": 0, "ok": 0, "failed": 0, "tokens": 0}

    # -- per-kind pieces --------------------------------------------------

    @abstractmethod
    def _auth_headers(self) -> dict[str, str]: ...

    @abstractmethod
    def _path(self) -> str: ...

    @abstractmethod
    def _payload(self, prompt: str) -> dict: ...

    @abstractmethod
    def _read(self, data: dict) -> tuple[str, str | None, int | None]:
        """(text, finish reason, tokens used). Raise ProviderError for a refusal."""

    def _retry_hint(self, resp: httpx.Response) -> float | None:
        m = _TRY_AGAIN.search(resp.text or "")
        return parse_duration(m.group(1)) if m else None

    def _park_hint(self, resp: httpx.Response) -> float | None:
        return None

    # -- shared -----------------------------------------------------------

    def estimate_tokens(self, prompt: str) -> int:
        # About four characters a token for English and code; good enough to
        # pace by until the provider reports the real count.
        return len(prompt) // 4 + self.config.output_tokens_est

    async def complete_once(self, prompt: str) -> Completion:
        ticket = await self.limiter.acquire(self.estimate_tokens(prompt))
        self.stats["calls"] += 1
        started = self.clock.now()
        try:
            resp = await self.client.post(self._path(), json=self._payload(prompt))
        except httpx.TimeoutException:
            raise ProviderError(self.name, "timed out", retryable=True)
        except httpx.HTTPError as exc:
            raise ProviderError(self.name, f"network error ({type(exc).__name__})", retryable=True)

        info = self.limiter.settle(ticket, None, resp.headers)
        if resp.status_code != 200:
            raise self._error_for(resp, info)
        try:
            data = resp.json()
        except ValueError:
            raise ProviderError(self.name, "answer was not JSON", status=200, retryable=True)
        text, finish, used = self._read(data)
        if used:
            self.limiter.settle(ticket, used)
            self.stats["tokens"] += used
        if not (text or "").strip():
            raise ProviderError(self.name, f"empty answer (finish reason: {finish or 'none'})",
                                status=200, retryable=True)
        return Completion(text=text, provider=self.name, model=self.model, tokens=used,
                          finish_reason=finish, latency=self.clock.now() - started)

    def _error_for(self, resp: httpx.Response, info: RateInfo | None) -> ProviderError:
        status = resp.status_code
        snippet = re.sub(r"\s+", " ", resp.text or "")[:200]
        retry_after = info.retry_after if info and info.retry_after is not None else self._retry_hint(resp)
        if status == 429:
            return ProviderError(self.name, f"HTTP 429 rate limited: {snippet}", status=status,
                                 retryable=True, retry_after=retry_after, park_for=self._park_hint(resp))
        if status in (401, 403):
            return ProviderError(self.name, f"HTTP {status}: key refused", status=status,
                                 retryable=False, park_for=AUTH_PARK_SECONDS)
        if status == 404:
            return ProviderError(self.name, f"HTTP 404 (wrong model or URL?): {snippet}", status=status,
                                 retryable=False, park_for=AUTH_PARK_SECONDS)
        if status == 408 or status >= 500:
            return ProviderError(self.name, f"HTTP {status}: {snippet}", status=status,
                                 retryable=True, retry_after=retry_after)
        return ProviderError(self.name, f"HTTP {status}: {snippet}", status=status, retryable=False)

    async def complete(self, prompt: str) -> Completion:
        # Used on its own, a provider still gets retries and back-off.
        return await ProviderChain([self], owns=False, clock=self.clock).complete(prompt)

    def get_stats(self) -> dict:
        return {**self.stats, "limiter": self.limiter.snapshot(),
                "parked_for": round(self.breaker.remaining(), 1)}

    async def close(self) -> None:
        await self.client.aclose()


class OpenAICompatProvider(HTTPProvider):
    """Any ``/chat/completions`` endpoint: NIM, Groq, Cerebras, OpenRouter, ..."""

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.config.api_key}"} if self.config.api_key else {}

    def _path(self) -> str:
        return "/chat/completions"

    def _payload(self, prompt: str) -> dict:
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
        }
        if self.config.json_mode:
            payload["response_format"] = {"type": "json_object"}
        return payload

    def _read(self, data: dict) -> tuple[str, str | None, int | None]:
        choices = data.get("choices") or []
        if not choices:
            raise ProviderError(self.name, f"no choices in answer: {str(data)[:200]}", status=200)
        choice = choices[0] or {}
        content = (choice.get("message") or {}).get("content")
        if isinstance(content, list):  # some servers send content parts
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        usage = data.get("usage") or {}
        return content or "", choice.get("finish_reason"), usage.get("total_tokens")


def build_provider(config: ProviderConfig, *, transport: httpx.AsyncBaseTransport | None = None,
                   clock: Clock | None = None) -> HTTPProvider:
    if config.kind == "gemini":
        from necromancer.agents.gemini_provider import GeminiProvider

        return GeminiProvider(config, transport=transport, clock=clock)
    if config.kind == "openai":
        return OpenAICompatProvider(config, transport=transport, clock=clock)
    raise ProviderConfigError(f"{config.name}: unknown kind '{config.kind}'")


# ---------------------------------------------------------------------------
# The chain
# ---------------------------------------------------------------------------

class ProviderChain(LLMProvider):
    """Ordered fallback with retries.

    Each try goes to the first provider that is not parked and could start
    within ``fallback_wait`` seconds; if none can, to the one free soonest.
    A failure counts against that provider's breaker and pushes its next
    call back (``Retry-After`` if it sent one, else exponential back-off with
    jitter), so the next try naturally moves down the chain.
    """

    def __init__(self, providers: list[HTTPProvider], *, max_tries: int | None = None,
                 fallback_wait: float | None = None, max_wait: float | None = None,
                 backoff_base: float = 2.0, backoff_cap: float = 60.0,
                 clock: Clock | None = None, rng: random.Random | None = None,
                 owns: bool = True, env: Env | None = None):
        if not providers:
            raise ProviderConfigError("the provider chain is empty")
        env = env or Env({})
        self.providers = providers
        self.max_tries = max_tries or _num(env.get("ARCHIVIST_CALL_TRIES"), int) or 5
        self.fallback_wait = fallback_wait if fallback_wait is not None else (
            _num(env.get("ARCHIVIST_FALLBACK_WAIT")) or 5.0)
        self.max_wait = max_wait if max_wait is not None else (_num(env.get("ARCHIVIST_MAX_WAIT")) or 600.0)
        self.backoff_base = backoff_base
        self.backoff_cap = backoff_cap
        self.clock = clock or providers[0].clock
        self.rng = rng or random.Random()
        self.owns = owns
        self.name = "+".join(p.name for p in providers)
        self.model = ",".join(p.model for p in providers)

    async def _pick(self, prompt: str, excluded: set[int]) -> HTTPProvider:
        while True:
            usable = [p for p in self.providers if id(p) not in excluded]
            if not usable:
                raise NoProviderAvailable("every provider refused this request")
            ready = [p for p in usable if p.breaker.available()]
            if not ready:
                soonest = min(p.breaker.remaining() for p in usable)
                if soonest > self.max_wait:
                    reasons = "; ".join(f"{p.name}: {p.breaker.last_reason or 'parked'}" for p in usable)
                    raise AllProvidersParked(
                        f"every provider is parked; the first is back in {soonest:.0f}s ({reasons})", soonest)
                logger.info(f"all providers parked, waiting {soonest:.0f}s")
                await self.clock.sleep(soonest)
                continue
            waits = [(p.limiter.wait_time(p.estimate_tokens(prompt)), i, p) for i, p in enumerate(ready)]
            for wait, _i, p in waits:
                if wait <= self.fallback_wait:
                    return p
            wait, _i, p = min(waits, key=lambda w: (w[0], w[1]))
            if wait > self.max_wait:
                raise AllProvidersParked(
                    f"every provider is out of budget; the first is free in {wait:.0f}s", wait)
            return p

    def _after_failure(self, p: HTTPProvider, err: ProviderError) -> None:
        p.stats["failed"] += 1
        p.fail_streak += 1
        if err.park_for:
            p.breaker.park(err.park_for, str(err))
            logger.warning(f"{p.name} parked for {err.park_for:.0f}s: {err}")
        elif p.breaker.failure(str(err)):
            logger.warning(f"{p.name} parked for {p.breaker.remaining():.0f}s after repeated failures: {err}")
        delay = err.retry_after if err.retry_after is not None else backoff_delay(
            p.fail_streak - 1, self.backoff_base, self.backoff_cap, self.rng)
        p.limiter.block_for(delay)

    async def complete(self, prompt: str) -> Completion:
        errors: list[str] = []
        excluded: set[int] = set()
        for _ in range(self.max_tries):
            try:
                p = await self._pick(prompt, excluded)
            except AllProvidersParked:
                if errors:
                    raise NoProviderAvailable("; ".join(errors[-4:]))
                raise
            except NoProviderAvailable:
                break
            try:
                result = await p.complete_once(prompt)
            except ProviderError as err:
                errors.append(str(err))
                logger.warning(f"{err}")
                self._after_failure(p, err)
                if not err.retryable:
                    excluded.add(id(p))
                continue
            p.breaker.success()
            p.fail_streak = 0
            p.stats["ok"] += 1
            return result
        raise NoProviderAvailable("; ".join(errors[-4:]) or "no provider could take the call")

    def get_stats(self) -> dict:
        return {p.label: p.get_stats() for p in self.providers}

    async def close(self) -> None:
        if self.owns:
            for p in self.providers:
                await p.close()


@dataclass
class ChainPlan:
    """What the settings say the chain is, before anything is built."""
    configs: list[ProviderConfig]

    @property
    def usable(self) -> list[ProviderConfig]:
        return [c for c in self.configs if not c.problems()]

    def describe(self) -> list[str]:
        lines = []
        for c in self.configs:
            pace = ", ".join(f"{k}={v}" for k, v in (("rpm", c.rpm), ("tpm", c.tpm), ("rpd", c.rpd)) if v)
            state = "ready" if not c.problems() else "not usable: " + "; ".join(c.problems())
            model = f"{c.model} (from {c.model_source})" if c.model else "none"
            lines.append(f"{c.name} [{c.kind}] {c.base_url or '(no URL)'} model={model} "
                         f"key={'set' if c.has_key else 'missing'} ({c.key_env})"
                         f"{' pace: ' + pace if pace else ''} -> {state}")
        return lines


def plan_chain(spec: str | None = None, model_option: str | None = None,
               env: Env | None = None) -> ChainPlan:
    env = env or Env()
    names = provider_names(spec, env)
    if not names:
        raise ProviderConfigError("no providers named: set ARCHIVIST_PROVIDERS (e.g. nim,groq) or pass --providers")
    models = parse_model_option(model_option, names)
    return ChainPlan([load_provider_config(n, env, models.get(n)) for n in names])


def build_chain(spec: str | None = None, model_option: str | None = None, *, env: Env | None = None,
                transport: httpx.AsyncBaseTransport | None = None, clock: Clock | None = None,
                **chain_kwargs) -> ProviderChain:
    """Build the chain from settings, skipping providers that are not usable.
    Raises ProviderConfigError, listing what is missing, if none are."""
    env = env or Env()
    plan = plan_chain(spec, model_option, env)
    usable = plan.usable
    if not usable:
        raise ProviderConfigError("no LLM provider is usable:\n  " + "\n  ".join(plan.describe()))
    for c in plan.configs:
        if c not in usable:
            logger.warning(f"skipping {c.name}: {'; '.join(c.problems())}")
    providers = [build_provider(c, transport=transport, clock=clock) for c in usable]
    return ProviderChain(providers, clock=clock or providers[0].clock, env=env, **chain_kwargs)
