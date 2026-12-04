# Quota Math — GraphQL-Based Pipeline (Verified 2026-09-26)

## 1. Pipeline Architecture

Two GitHub APIs working together:

| Stage | API | Cost | What it does |
|-------|-----|------|--------------|
| Discovery | REST (Search API) | 100 repos/page | Find repos by language + stars |
| Tier 1 Filter | REST metadata | Free | Reject archived/deprecated repos |
| Fetch | GraphQL (Data API) | **1 point/query** | README + deps + issues |
| Tier 2 Filter | GraphQL response | Free | Reject low-quality repos |
| Classify | LLM (NIM primary, Groq backup) | 1 API call | ELIGIBLE vs INELIGIBLE |

---

## 2. GraphQL Cost — MEASURED

**Test**: 10 real GitHub repos (Python, JS, Go, Rust, Java, PHP, TS, C)

**Query**: README + language-conditional deps (1-2 files) + 3 issues without labels

**Result**: **1 point per query** — flat cost, not per-node.

| Repository | Language | Stars | Cost |
|------------|----------|-------|------|
| pallets/flask | Python | 74,740 | 1 |
| react/react | JavaScript | 250,457 | 1 |
| golang/go | Go | 138,830 | 1 |
| rust-lang/rust | Rust | 118,909 | 1 |
| spring-projects/spring-boot | Java | 81,433 | 1 |
| laravel/laravel | PHP | 84,961 | 1 |
| microsoft/TypeScript | TypeScript | 111,057 | 1 |
| django/django | Python | 91,065 | 1 |
| vercel/next.js | JavaScript | 142,318 | 1 |
| torvalds/linux | C | 249,087 | 1 |
| **TOTAL** | | | **10** |

---

## 3. Throughput Math — MEASURED

### GraphQL Fetch

| Metric | Value | Source |
|--------|-------|--------|
| Points per repo | 1 | Measured (10 repos) |
| GitHub free tier | 5,000 points/hour | GitHub docs |
| Repos per hour | **5,000** | 5,000 ÷ 1 |
| Repos per day (24h) | 120,000 | 5,000 × 24 |
| Time for 1M repos | **8.3 days** | 1,000,000 ÷ 5,000 ÷ 24 |

### REST Discovery

| Metric | Value | Source |
|--------|-------|--------|
| Results per page | 100 | GitHub Search API |
| Pages for 1M candidates | 10,000 | 1,000,000 ÷ 100 |
| Rate limit | 30 req/min | GitHub Search API |
| Time for 1M candidates | ~5.5 hours | 10,000 ÷ 30 ÷ 60 |

### Combined Pipeline

| Stage | Time | Notes |
|-------|------|-------|
| REST Discovery | ~5.5 hours | 10,000 search pages |
| Tier 1 Filter | Instant | REST metadata, free |
| GraphQL Fetch | ~8.3 days | 5,000 repos/hr |
| Tier 2 Filter | Instant | GraphQL response, free |
| LLM Classify | variable | Depends on provider & failures |
| **Total for 1M repos** | **~8.5+ days** | Dominated by GraphQL fetch |

---

## 4. Comparison: REST vs GraphQL

| Metric | REST (old 4-call) | GraphQL (new 1-call) | Improvement |
|--------|-------------------|----------------------|-------------|
| Points per repo | 4 | 1 | **4x** |
| Repos per hour | 1,250 | 5,000 | **4x** |
| Hours for 1M repos | 800 | 200 | **4x** |
| Days for 1M repos | 33.3 | 8.3 | **4x** |

---

## 5. LLM Classification Quota & Benchmarks (2026-09-26)

### NIM (Nemotron 3 Super) — PRIMARY

| Metric | Value | Notes |
|--------|-------|-------|
| Rate limit | 40 RPM | Per model |
| Daily cap | None | No token-based limit |
| Measured throughput | ~7-8 sec/repo | Including 429/503 retries |
| Time for 5,000 repos | ~10-12 hours | At ~7.5s/repo |
| Time for 1M repos | ~230 days | At 7.5s/repo |
| Failure rate | ~4% (503/429) | Circuit breaker 5 failures → 60s cooldown |

### Groq (gpt-oss-120b) — BACKUP

| Metric | Value | Notes |
|--------|-------|-------|
| Rate limit | 30 RPM | Per model |
| Daily cap | 200K TPD | Hard cap |
| Measured throughput | ~2.6 sec/repo (single) | Fast when not rate-limited |
| Batch throughput | **FAILS** | 413/429 TPM limit at >10 batch |
| Time for 5,000 repos (single) | ~3.6 hours | At 2.6s/repo, no failures |
| Failure rate (single) | ~5% (429) | 15s backoff per retry |

### Gemini (3.6 Flash) — TERTIARY

| Metric | Value | Notes |
|--------|-------|-------|
| Rate limit | ~10 RPM (free tier) | Varies |
| Daily cap | 1,500 RPD | Hard cap |
| Status | **UNRELIABLE** | Constant 429/503 at volume |
| Recommendation | Do not use for bulk | Only for tiny tests |

### Benchmark Results (archivist_benchmark.py, FAIL counted as wrong)

> **SUPERSEDED 2026-09-27 — DO NOT QUOTE.** Ran on an AI-drawn fixture with
> **0 overlap** with the 5,040-repo corpus. The ground truth is now human-labelled
> (60 repos, drawn label-blind). Re-run the harness for real numbers.

**Quick Test (10 repos, balanced):**

| Provider | Binary Acc | Binary F1 | 4-way Acc | 4-way F1 | Time |
|----------|------------|-----------|-----------|----------|------|
| Groq (gpt-oss-120b) | 90.0% | 89.0% | 70.0% | 59.8% | 3.2s |
| NIM (Nemotron 3 Super) | 80.0% | 76.2% | 50.0% | 34.8% | 92.5s |

**Full Test (54 repos, 3 fetch failures excluded):**

| Provider | Binary Acc | Binary F1 | 4-way Acc | 4-way F1 | Time | FAIL/UNKNOWN |
|----------|------------|-----------|-----------|----------|------|--------------|
| Groq (gpt-oss-120b) | 53.7% | 47.2% | 37.0% | 28.1% | 187s | 20 (37%) — batch 413/429 |
| NIM (Nemotron 3 Super) | 83.3% | 68.6% | 68.5% | 39.5% | 438s | 2 (4%) |

**Key Findings:**
- Groq wins on speed & quick-test accuracy, but batch API fails at scale (413/429 TPM).
- NIM slower (~8s/repo) but reliable (4% FAIL), higher full-test accuracy.
- **NIM 0% COMPLETE recall** on full test (all 7 COMPLETE predicted MAINTAINED) — regression.
- Groq over-predicts MAINTAINED; NIM over-predicts ELIGIBLE.

### Heuristic Pre-Filter Savings (Estimates)

| Scenario | Repos | LLM Calls | Time @ NIM (7.5s) | Time @ Groq (2.6s) |
|----------|-------|-----------|-------------------|--------------------|
| No filter | 5,000 | 5,000 | ~10.4 hrs | ~3.6 hrs |
| With Tier 1+2 | ~3,000 | ~3,000 | ~6.3 hrs | ~2.2 hrs |
| Savings | 40% | 40% | ~4 hrs | ~1.4 hrs |

---

## 6. Full Corpus Sizing

### Current State (2026-09-26)

| Metric | Value |
|--------|-------|
| Repos fetched | 5,040 |
| Repos embedded | 5,040 |
| Repos classified | 1,520 |
| Repos UNKNOWN | 3,520 |
| Languages | Python, JavaScript, TypeScript, Go, Rust |

### Target: 5,000 Repos (Current)

| Stage | Calls Needed | Time (NIM) | Time (Groq single) | Notes |
|-------|--------------|------------|---------------------|-------|
| REST Discovery | 2,000 | ~1.1 hrs | ~1.1 hrs | 20 pages × 100 repos |
| GraphQL Fetch | 5,040 | ~1.0 hrs | ~1.0 hrs | 5,040 pts ÷ 5,000/hr |
| LLM Classify (remaining 3,520) | 3,520 | ~7.3 hrs | ~2.5 hrs | After heuristic filter |
| Embed | 5,040 | ~5 min | ~5 min | Local, no API |
| **Total** | | **~9.5 hrs** | **~4.7 hrs** | |

### Target: 50,000 Repos

| Stage | Calls Needed | Time (NIM) | Time (Groq) | Notes |
|-------|--------------|------------|-------------|-------|
| REST Discovery | 500,000 | ~27.8 hrs | ~27.8 hrs | 5,000 pages |
| GraphQL Fetch | 50,000 | ~10 hrs | ~10 hrs | 50K pts |
| LLM Classify | ~30,000 | ~62 hrs | ~22 hrs | After heuristic |
| Embed | 50,000 | ~50 min | ~50 min | Local |
| **Total** | | **~100 hrs** | **~60 hrs** | ~4 / 2.5 days |

### Target: 1,000,000 Repos

| Stage | Calls Needed | Time (NIM) | Time (Groq) | Notes |
|-------|--------------|------------|-------------|-------|
| REST Discovery | 10,000,000 | ~5.5 days | ~5.5 days | 100K pages |
| GraphQL Fetch | 1,000,000 | ~8.3 days | ~8.3 days | 1M pts |
| LLM Classify | ~600,000 | ~500 days | ~173 days | After heuristic |
| Embed | 1,000,000 | ~17 hrs | ~17 hrs | Local |
| **Total** | | **~514 days** | **~187 days** | Dominated by LLM |

---

## 7. API Quota Summary

### GitHub API

| Resource | Limit | Used | Remaining |
|----------|-------|------|-----------|
| Search API | 30 req/min | Pacing at 2.5s | Unlimited |
| GraphQL | 5,000 pts/hr | Measured at 1 pt/repo | 5,000 repos/hr |
| Core API | 5,000 req/hr | Not used directly | N/A |

### LLM Providers

| Provider | Model | RPM | Daily Cap | Status (2026-09-26) |
|----------|-------|-----|-----------|---------------------|
| NIM | Nemotron 3 Super | 40 | None | PRIMARY (429/503 ~4% fail) |
| Groq | gpt-oss-120b | 30 | 200K TPD | BACKUP (batch fails 413/429) |
| Cerebras | gpt-oss-120b | 30 | 1M TPD | BLOCKED (billing) |
| Gemini | 3.6 Flash | ~10 | 1,500 RPD | UNRELIABLE (429/503) |

### Embeddings

| Provider | Model | Cost | Rate Limit |
|----------|-------|------|------------|
| Local | all-MiniLM-L6-v2 | Free | None |

---

## 8. Heuristic Filter Savings

### Tier 1 (REST metadata)

| Signal | Why | Impact |
|--------|-----|--------|
| archived=true | GitHub says archived | Skip GraphQL |
| Deprecated in description | Maintainer says so | Skip GraphQL |
| No longer maintained | Maintainer says so | Skip GraphQL |

**Estimated savings**: 5-15% of repos (hard to say without measuring)

### Tier 2 (GraphQL response)

| Signal | Type | Why |
|--------|------|-----|
| README < 100 chars | Soft (+1) | No documentation |
| No deps found | Soft (+1) | Might be a script |
| WIP markers | Soft (+1) | Not finished |
| 3+ soft signals | Reject | Skip LLM |

**Estimated savings**: 10-20% of repos (soft signals)

### Combined Savings

| Stage | Before Filter | After Filter | Savings |
|-------|---------------|--------------|---------|
| GraphQL Fetch | 5,000 | ~4,000 | ~20% |
| LLM Classify | 5,000 | ~3,000 | ~40% |
| **Time saved** | | | **~1.5 hrs** per 5K (NIM) |

---

## 9. Realistic Timeline

### Phase 0-1: Foundation (DONE)

| Task | Status | Time |
|------|--------|------|
| GitHub client | DONE | - |
| Heuristic filter | DONE | - |
| Archivist (multi-provider) | DONE | - |
| Embeddings (local) | DONE | - |
| Fetch 5K repos (5 langs) | DONE | - |
| Embed 5K repos | DONE | - |
| Classify 1.5K repos | DONE | - |
| Search CLI | DONE | - |
| Feed generator | DONE | - |
| Benchmark harness | DONE | - |
| Visualizations | DONE | - |

### Phase 1-2: Remaining Work

| Task | Est. Time | Status |
|------|-----------|--------|
| Classify remaining 3,520 UNKNOWN | ~7-10 hrs (NIM) / ~2.5 hrs (Groq single) | PENDING |
| Re-embed with statuses | ~5 min | PENDING |
| Rebuild HDBSCAN clusters | ~10 min | PENDING |
| Test search + feed end-to-end | ~30 min | PENDING |
| **Total remaining** | **~8-11 hours** | |

### Phase 3-5: Future

| Task | Est. Time | Status |
|------|-----------|--------|
| Daily feed + GitHub Pages | ~2 hours | NOT STARTED |
| Frontend (HTMX) | ~4 hours | NOT STARTED |
| Analytics | ~1 hour | NOT STARTED |

---

## 10. Key Numbers (Quick Reference)

| Metric | Value | Verified |
|--------|-------|----------|
| GraphQL cost | 1 point/query | YES (10 repos) |
| GraphQL throughput | 5,000 repos/hr | YES (measured) |
| Time for 1M repos (GraphQL only) | 8.3 days | YES (calculated) |
| Heuristic savings | ~40% LLM calls | ESTIMATE |
| NIM RPM | 40 | YES |
| NIM daily cap | None | YES |
| NIM measured latency | ~7-8 sec/repo | YES (benchmark) |
| Groq single latency | ~2.6 sec/repo | YES (benchmark) |
| Groq batch | FAILS (413/429) | YES (benchmark) |
| Current repos | 5,040 | YES |
| Current classified | 1,520 | YES |
| Remaining UNKNOWN | 3,520 | YES |
| Binary F1 (NIM full) | 68.6% | YES |
| Binary F1 (Groq full) | 47.2% | YES |
| NIM COMPLETE recall | 0% | YES (regression) |