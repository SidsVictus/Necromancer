import asyncio
import json
import os
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional
import httpx
from loguru import logger

from necromancer.config import settings
from necromancer.db.models import Repo, RepoStatus
from necromancer.utils.heuristic_filter import heuristic_classify, should_skip_llm, HeuristicResult
from necromancer.utils.readme_stats import (
    LINK_DUMP_PCT,
    MIN_LINK_LINES,
    link_line_count,
    link_line_pct,
)


@dataclass
class ArchivistResult:
    status: RepoStatus
    reason: str
    heuristic: Optional[HeuristicResult] = None


ARCHIVIST_PROMPT = """Classify this GitHub repo as ELIGIBLE (usable, finished) or INELIGIBLE (abandoned, dead, generated junk).
Do NOT use commit recency alone. A finished tool can be old and still ELIGIBLE.
Bots can push forever: recent commits do NOT prove a human maintains a repo.

sub_status choices:
  MAINTAINED - alive, a human is still evolving it
  COMPLETE   - scope-bound and finished; old is fine
  ABANDONED  - was useful, neglected mid-life
  DEAD       - archived, EOL, superseded, empty or spam
  GENERATED  - bot-produced link dump / star list: no original content

OUTPUT ONLY A JSON OBJECT. No explanation, no thinking, no markdown.
{{"eligibility": "ELIGIBLE|INELIGIBLE", "sub_status": "COMPLETE|MAINTAINED|ABANDONED|DEAD|GENERATED", "reason": "..."}}

Input:
Name: {full_name}
Description: {description}
Language: {language}; Stars: {stars}; Size: {size_kb} KB; License: {license}; Created: {created_at}
Topics: {topics}
Top-level files: {file_tree}
README link-ratio: {link_ratio}% of lines are "- [name](url)" bullets ({link_count} such lines;
  >= {link_dump_pct}% AND >= {min_link_lines} lines = generated link dump. A short README that is
  only a nav/plugin/feature list is NOT a dump.)
README ({readme_len} chars total, first 2000 shown): {readme}
Dependencies: {deps}
Last commit: {last_commit_days} days ago
Open issues (sample): {issues}"""

BATCH_PROMPT_HEADER = """You are a senior engineer classifying GitHub repositories for a discovery engine.
Classify each repo as ELIGIBLE or INELIGIBLE.

CRITICAL RULE: Do NOT use commit recency alone. A finished, scope-bound tool with no open TODOs
can be years old and still ELIGIBLE. A bot can push on a schedule forever, so recent commits
alone do not prove a human maintains a repo.

ELIGIBLE = finished-and-useful OR actively maintained.
INELIGIBLE = abandoned mid-way OR empty/spam OR generated content (link dump, star list).

sub_status: MAINTAINED, COMPLETE, ABANDONED, DEAD, or GENERATED
(GENERATED = README is mostly "- [name](url)" bullets / description says curated-or-auto-updated list).

Return a JSON ARRAY with one object per repo, in the same order as input.
Each object: {{"repo_id": <number>, "eligibility": "ELIGIBLE|INELIGIBLE", "sub_status": "COMPLETE|MAINTAINED|ABANDONED|DEAD|GENERATED", "reason": "..."}}

Repos to classify:
"""


class LLMProvider(ABC):
    @abstractmethod
    async def classify(self, prompt: str) -> dict:
        pass

    @abstractmethod
    async def classify_batch(self, prompt: str, expected_len: int) -> list[dict]:
        pass

    @abstractmethod
    async def close(self):
        pass


class NIMProvider(LLMProvider):
    """NVIDIA NIM provider with circuit-breaker and retry logic.

    Circuit breaker: after MAX_CONSECUTIVE_FAILURES consecutive failures,
    opens the circuit for COOLDOWN_SECONDS before retrying.

    Retry: on 429/503/timeout, retries up to MAX_RETRIES times with
    exponential backoff. Never guesses — returns UNKNOWN after all retries.

    Pacing: waits MINPACE_SECONDS between requests to stay under 40 RPM.
    """

    MAX_RETRIES = 3
    MAX_CONSECUTIVE_FAILURES = 5
    COOLDOWN_SECONDS = 60
    MIN_PACE_SECONDS = 1.5

    def __init__(self, model: str = "nvidia/nemotron-3-super-120b-a12b"):
        self.api_key = settings.nvidia_api_key
        self.model = model
        self.base_url = "https://integrate.api.nvidia.com/v1"
        self.client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=60.0,
            headers={"Authorization": f"Bearer {self.api_key}"},
        )
        # Circuit breaker state
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0
        self._last_request_end = 0.0
        # Stats
        self._total_requests = 0
        self._total_failures = 0
        self._total_retries = 0

    def _check_circuit(self) -> float:
        """Return how long to wait if circuit is open, else 0."""
        if self._consecutive_failures >= self.MAX_CONSECUTIVE_FAILURES:
            remaining = self._circuit_open_until - time.monotonic()
            if remaining > 0:
                return remaining
            # Circuit cooldown expired, half-open: allow one request
            logger.info(f"NIM circuit breaker: half-open after {self.COOLDOWN_SECONDS}s cooldown")
        return 0.0

    def _record_success(self):
        self._consecutive_failures = 0
        self._total_requests += 1

    def _record_failure(self):
        self._consecutive_failures += 1
        self._total_requests += 1
        self._total_failures += 1
        if self._consecutive_failures >= self.MAX_CONSECUTIVE_FAILURES:
            self._circuit_open_until = time.monotonic() + self.COOLDOWN_SECONDS
            logger.warning(
                f"NIM circuit breaker OPEN: {self._consecutive_failures} consecutive failures, "
                f"cooling down for {self.COOLDOWN_SECONDS}s"
            )

    async def _paced_request(self, payload: dict) -> httpx.Response:
        """Make a request with pacing between calls."""
        # Respect circuit breaker
        cooldown = self._check_circuit()
        if cooldown > 0:
            logger.info(f"NIM circuit open, waiting {cooldown:.0f}s...")
            await asyncio.sleep(cooldown)

        # Pace between requests
        now = time.monotonic()
        wait = self.MIN_PACE_SECONDS - (now - self._last_request_end)
        if wait > 0:
            await asyncio.sleep(wait)

        resp = await self.client.post("/chat/completions", json=payload)
        self._last_request_end = time.monotonic()
        return resp

    def _extract_json(self, content: str) -> dict:
        """Extract JSON from LLM response."""
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            pass
        match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', content, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(1))
            except json.JSONDecodeError:
                pass
        match = re.search(r'\{.*?\}', content, re.DOTALL)
        if match:
            try:
                return json.loads(match.group())
            except json.JSONDecodeError:
                pass
        raise ValueError(f"Could not extract valid JSON from: {content[:200]}")

    async def classify(self, prompt: str) -> dict:
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.1,
            "max_tokens": 800,
        }

        last_error = None
        for attempt in range(self.MAX_RETRIES + 1):
            try:
                resp = await self._paced_request(payload)

                if resp.status_code == 429:
                    retry_after = float(resp.headers.get("Retry-After", "10"))
                    self._total_retries += 1
                    logger.warning(f"NIM 429, waiting {retry_after}s (attempt {attempt + 1}/{self.MAX_RETRIES + 1})")
                    await asyncio.sleep(retry_after)
                    last_error = "429"
                    continue

                if resp.status_code == 503:
                    wait = (2 ** attempt) * 2
                    self._total_retries += 1
                    logger.warning(f"NIM 503 overloaded, waiting {wait}s (attempt {attempt + 1}/{self.MAX_RETRIES + 1})")
                    await asyncio.sleep(wait)
                    last_error = "503"
                    continue

                if resp.status_code != 200:
                    body = resp.text[:300]
                    logger.error(f"NIM HTTP {resp.status_code}: {body}")
                    last_error = f"HTTP_{resp.status_code}"
                    if attempt < self.MAX_RETRIES:
                        self._total_retries += 1
                        await asyncio.sleep(2 ** attempt)
                        continue
                    break

                data = resp.json()
                content = data["choices"][0].get("message", {}).get("content", "")
                if not content:
                    last_error = "EMPTY_CONTENT"
                    if attempt < self.MAX_RETRIES:
                        self._total_retries += 1
                        await asyncio.sleep(2)
                        continue
                    break

                result = self._extract_json(content)
                self._record_success()
                return result

            except httpx.TimeoutException:
                last_error = "TIMEOUT"
                self._total_retries += 1
                logger.warning(f"NIM timeout (attempt {attempt + 1}/{self.MAX_RETRIES + 1})")
                if attempt < self.MAX_RETRIES:
                    await asyncio.sleep(2 ** attempt)
                    continue
            except Exception as e:
                last_error = str(e)[:100]
                self._total_retries += 1
                logger.warning(f"NIM error (attempt {attempt + 1}/{self.MAX_RETRIES + 1}): {e}")
                if attempt < self.MAX_RETRIES:
                    await asyncio.sleep(2)
                    continue

        self._record_failure()
        raise Exception(f"NIM failed after {self.MAX_RETRIES + 1} attempts: {last_error}")

    async def classify_batch(self, prompt: str, expected_len: int) -> list[dict]:
        """Batch classification — sends each repo individually with circuit-breaker."""
        # NIM doesn't handle batch prompts well. Classify one at a time.
        results = []
        for _ in range(expected_len):
            # Extract single-repo prompt from batch prompt (best effort)
            # For now, fall through to single classify
            raise NotImplementedError("NIMProvider uses batch_size=1 — call classify() per repo")

    def get_stats(self) -> dict:
        return {
            "total_requests": self._total_requests,
            "total_failures": self._total_failures,
            "total_retries": self._total_retries,
            "consecutive_failures": self._consecutive_failures,
            "circuit_open": self._consecutive_failures >= self.MAX_CONSECUTIVE_FAILURES,
        }

    async def close(self):
        stats = self.get_stats()
        logger.info(f"NIM provider stats: {stats}")
        await self.client.aclose()


class NVIDIAProvider(LLMProvider):
    """Legacy NIM provider — kept for backward compat. Use NIMProvider instead."""
    def __init__(self, model: str = "deepseek-ai/deepseek-v4-pro-0813"):
        self.api_key = settings.nvidia_api_key
        self.model = model
        self.base_url = "https://integrate.api.nvidia.com/v1"
        self.client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=120.0,
            headers={"Authorization": f"Bearer {self.api_key}"},
        )

    async def classify(self, prompt: str) -> dict:
        resp = await self.client.post(
            "/chat/completions",
            json={
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
                "max_tokens": 500,
                "response_format": {"type": "json_object"},
            },
        )
        resp.raise_for_status()
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        return json.loads(content)

    async def classify_batch(self, prompt: str, expected_len: int) -> list[dict]:
        resp = await self.client.post(
            "/chat/completions",
            json={
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
                "max_tokens": 500 * expected_len,
            },
        )
        resp.raise_for_status()
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        try:
            result = json.loads(content)
            if isinstance(result, list):
                return result
        except json.JSONDecodeError:
            pass
        match = re.search(r'\[.*\]', content, re.DOTALL)
        if match:
            return json.loads(match.group())
        raise ValueError(f"Could not extract JSON array from: {content[:200]}")

    async def close(self):
        await self.client.aclose()


class GroqProvider(LLMProvider):
    def __init__(self, model: str = "openai/gpt-oss-120b"):
        self.api_key = settings.groq_api_key
        self.model = model
        self.base_url = "https://api.groq.com/openai/v1"
        self.client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=60.0,
            headers={"Authorization": f"Bearer {self.api_key}"},
        )

    def _extract_json(self, content: str) -> dict:
        """Extract JSON object from LLM response."""
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            pass
        match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', content, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(1))
            except json.JSONDecodeError:
                pass
        match = re.search(r'\{.*?\}', content, re.DOTALL)
        if match:
            try:
                return json.loads(match.group())
            except json.JSONDecodeError:
                pass
        raise ValueError(f"Could not extract valid JSON from response: {content[:200]}")

    def _extract_json_array(self, content: str, expected_len: int) -> list[dict]:
        """Extract JSON array from LLM response, validate length."""
        try:
            data = json.loads(content)
            if isinstance(data, list) and len(data) == expected_len:
                return data
        except json.JSONDecodeError:
            pass
        match = re.search(r'```(?:json)?\s*(\[.*?\])\s*```', content, re.DOTALL)
        if match:
            try:
                data = json.loads(match.group(1))
                if isinstance(data, list) and len(data) == expected_len:
                    return data
            except json.JSONDecodeError:
                pass
        match = re.search(r'\[.*\]', content, re.DOTALL)
        if match:
            try:
                data = json.loads(match.group())
                if isinstance(data, list) and len(data) == expected_len:
                    return data
            except json.JSONDecodeError:
                pass
        raise ValueError(f"Could not extract valid JSON array (len={expected_len}) from: {content[:200]}")

    async def classify(self, prompt: str) -> dict:
        for attempt in range(3):
            try:
                resp = await self.client.post(
                    "/chat/completions",
                    json={
                        "model": self.model,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.1,
                        "max_tokens": 500,
                    },
                )
                if resp.status_code == 429:
                    wait = (attempt + 1) * 15
                    logger.warning(f"Groq 429, waiting {wait}s (attempt {attempt + 1}/3)")
                    await asyncio.sleep(wait)
                    continue
                if resp.status_code != 200:
                    body = resp.text[:500]
                    logger.error(f"Groq HTTP {resp.status_code}: {body}")
                resp.raise_for_status()
                data = resp.json()
                content = data["choices"][0]["message"]["content"]
                return self._extract_json(content)
            except (httpx.HTTPStatusError, ValueError) as e:
                if isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 429 and attempt < 2:
                    wait = (attempt + 1) * 15
                    logger.warning(f"Groq 429, waiting {wait}s (attempt {attempt + 1}/3)")
                    await asyncio.sleep(wait)
                    continue
                if attempt == 2:
                    raise
                logger.warning(f"Groq parse/HTTP error (attempt {attempt + 1}/3): {e}")
                await asyncio.sleep(2)
        raise Exception("Groq failed after 3 attempts")

    async def classify_batch(self, prompt: str, expected_len: int) -> list[dict]:
        for attempt in range(3):
            try:
                resp = await self.client.post(
                    "/chat/completions",
                    json={
                        "model": self.model,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.1,
                        "max_tokens": 500 * expected_len,
                    },
                )
                if resp.status_code == 429:
                    wait = (attempt + 1) * 15
                    logger.warning(f"Groq batch 429, waiting {wait}s (attempt {attempt + 1}/3)")
                    await asyncio.sleep(wait)
                    continue
                if resp.status_code != 200:
                    body = resp.text[:500]
                    logger.error(f"Groq HTTP {resp.status_code}: {body}")
                resp.raise_for_status()
                data = resp.json()
                content = data["choices"][0]["message"]["content"]
                return self._extract_json_array(content, expected_len)
            except (httpx.HTTPStatusError, ValueError) as e:
                if isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 429 and attempt < 2:
                    wait = (attempt + 1) * 15
                    logger.warning(f"Groq batch 429, waiting {wait}s (attempt {attempt + 1}/3)")
                    await asyncio.sleep(wait)
                    continue
                if attempt == 2:
                    raise
                logger.warning(f"Groq batch error (attempt {attempt + 1}/3): {e}")
                await asyncio.sleep(2)
        raise Exception("Groq batch failed after 3 attempts")

    async def close(self):
        await self.client.aclose()


class Archivist:
    def __init__(self, provider: LLMProvider):
        self.provider = provider

    def _parse_dt(self, value: str | datetime | None) -> datetime | None:
        if not value:
            return None
        if isinstance(value, datetime):
            if value.tzinfo is None:
                return value.replace(tzinfo=timezone.utc)
            return value
        for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
        return None

    def _format_prompt(self, repo: Repo) -> str:
        deps_str = "None"
        if repo.deps:
            try:
                deps_data = json.loads(repo.deps)
                deps_str = json.dumps(deps_data, indent=2)[:2000]
            except:
                deps_str = repo.deps[:2000]

        last_commit_days = 0
        pushed_at = self._parse_dt(repo.pushed_at)
        if pushed_at:
            now = datetime.now(timezone.utc)
            if pushed_at.tzinfo is None:
                pushed_at = pushed_at.replace(tzinfo=timezone.utc)
            last_commit_days = (now - pushed_at).days

        issues_str = "Not fetched"

        readme = repo.readme or "No README"
        if len(readme) > 2000:
            readme = readme[:2000] + "..."

        topics_raw = repo.topics or ""
        try:
            topics_str = ", ".join(str(t) for t in json.loads(topics_raw)) or "none"
        except (ValueError, TypeError):
            topics_str = topics_raw[:300] or "none"

        return ARCHIVIST_PROMPT.format(
            full_name=repo.full_name,
            description=(repo.description or "(no description)")[:500],
            language=repo.language or "unknown",
            stars=repo.stars or 0,
            size_kb=repo.size_kb if repo.size_kb is not None else "unknown",
            license=repo.license or "none",
            created_at=str(repo.created_at or "unknown")[:10],
            topics=topics_str,
            file_tree=repo.file_tree or "(not fetched)",
            link_ratio=link_line_pct(repo.readme),
            link_count=link_line_count(repo.readme),
            link_dump_pct=LINK_DUMP_PCT,
            min_link_lines=MIN_LINK_LINES,
            readme_len=len(repo.readme or ""),
            readme=readme,
            deps=deps_str,
            last_commit_days=last_commit_days,
            issues=issues_str,
        )

    async def classify(self, repo: Repo) -> ArchivistResult:
        # Run heuristic first
        heuristic = heuristic_classify(repo)
        if should_skip_llm(heuristic):
            logger.info(f"Heuristic skip {repo.full_name}: {heuristic.status.value} ({heuristic.confidence:.0%})")
            return ArchivistResult(
                status=heuristic.status,
                reason="; ".join(heuristic.reasons),
                heuristic=heuristic,
            )

        prompt = self._format_prompt(repo)
        try:
            result = await self.provider.classify(prompt)
            return self._parse_result(result, heuristic)
        except Exception as e:
            logger.error(f"Archivist LLM error for {repo.full_name}: {e}")
            return ArchivistResult(
                status=RepoStatus.UNKNOWN,
                reason=f"LLM classification failed after retries: {type(e).__name__}",
                heuristic=heuristic,
            )

    def _parse_result(self, result: dict, heuristic: Optional[HeuristicResult] = None) -> ArchivistResult:
        """Parse LLM JSON response into ArchivistResult."""
        primary = result.get("eligibility", result.get("status", "UNKNOWN"))
        sub = result.get("sub_status", "UNKNOWN")
        if sub == "GENERATED":
            # Content type beats the model's own eligibility vote: a link dump is
            # INELIGIBLE even if the model noticed the repo pushes on a schedule.
            status = RepoStatus.GENERATED
        elif primary == "ELIGIBLE":
            if sub == "COMPLETE":
                status = RepoStatus.COMPLETE
            elif sub == "MAINTAINED":
                status = RepoStatus.MAINTAINED
            else:
                status = RepoStatus.MAINTAINED
        elif primary == "INELIGIBLE":
            if sub == "ABANDONED":
                status = RepoStatus.ABANDONED
            elif sub == "DEAD":
                status = RepoStatus.DEAD
            else:
                status = RepoStatus.ABANDONED
        else:
            status = RepoStatus.UNKNOWN
        reason = result.get("reason", "No reason provided")
        return ArchivistResult(status=status, reason=reason, heuristic=heuristic)

    def _build_batch_prompt(self, repos: list[Repo]) -> str:
        """Build a batch classification prompt for multiple repos."""
        parts = [BATCH_PROMPT_HEADER]
        for i, repo in enumerate(repos):
            deps_str = "None"
            if repo.deps:
                try:
                    deps_data = json.loads(repo.deps)
                    deps_str = json.dumps(deps_data, indent=2)[:1000]
                except Exception:
                    deps_str = repo.deps[:1000]

            last_commit_days = 0
            pushed_at = self._parse_dt(repo.pushed_at)
            if pushed_at:
                now = datetime.now(timezone.utc)
                if pushed_at.tzinfo is None:
                    pushed_at = pushed_at.replace(tzinfo=timezone.utc)
                last_commit_days = (now - pushed_at).days

            readme = repo.readme or "No README"
            if len(readme) > 1500:
                readme = readme[:1500] + "..."

            size_str = f"{repo.size_kb}KB" if repo.size_kb is not None else "unknown"

            parts.append(
                f"REPO {i}: {repo.full_name}\n"
                f"Description: {(repo.description or '(no description)')[:300]}\n"
                f"Meta: language={repo.language or 'unknown'} stars={repo.stars or 0} "
                f"size={size_str} license={repo.license or 'none'}\n"
                f"Top-level files: {repo.file_tree or '(not fetched)'}\n"
                f"README link-ratio: {link_line_pct(repo.readme)}% of lines are link bullets "
                f"({link_line_count(repo.readme)} such lines; >= {LINK_DUMP_PCT}% and "
                f">= {MIN_LINK_LINES} lines = generated link dump)\n"
                f"README: {readme}\n"
                f"Dependencies: {deps_str}\n"
                f"Last commit: {last_commit_days} days ago\n"
            )
        return "\n".join(parts)

    async def classify_batch(self, repos: list[Repo], pace_seconds: float = 2.5) -> list[ArchivistResult]:
        """Classify a batch of repos in a single LLM call (Section 4)."""
        if not repos:
            return []

        # Separate repos that can skip LLM from those that need it
        results: list[Optional[ArchivistResult]] = [None] * len(repos)
        need_llm = []

        for i, repo in enumerate(repos):
            heuristic = heuristic_classify(repo)
            if should_skip_llm(heuristic):
                results[i] = ArchivistResult(
                    status=heuristic.status,
                    reason="; ".join(heuristic.reasons),
                    heuristic=heuristic,
                )
            else:
                need_llm.append((i, repo, heuristic))

        if not need_llm:
            return results

        # Batch call for repos that need LLM
        batch_repos = [r for _, r, _ in need_llm]
        prompt = self._build_batch_prompt(batch_repos)

        try:
            parsed = await self.provider.classify_batch(prompt, len(batch_repos))

            for j, (idx, repo, heuristic) in enumerate(need_llm):
                if j < len(parsed):
                    results[idx] = self._parse_result(parsed[j], heuristic)
                else:
                    results[idx] = ArchivistResult(
                        status=RepoStatus.UNKNOWN,
                        reason="Batch response too short",
                        heuristic=heuristic,
                    )
        except Exception as e:
            logger.error(f"Batch LLM error: {e}")
            for idx, repo, heuristic in need_llm:
                results[idx] = ArchivistResult(
                    status=RepoStatus.UNKNOWN,
                    reason=f"Batch LLM failed: {type(e).__name__}",
                    heuristic=heuristic,
                )

        return [r for r in results if r is not None]

    async def close(self):
        await self.provider.close()


async def get_archivist(provider: str = "groq") -> Archivist:
    if provider == "groq":
        return Archivist(GroqProvider())
    if provider == "nim":
        return Archivist(NIMProvider())
    if provider == "gemini":
        from necromancer.agents.gemini_provider import GeminiProvider
        return Archivist(GeminiProvider())
    return Archivist(NVIDIAProvider())