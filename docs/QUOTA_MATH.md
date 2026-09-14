# Quota Math — Real Numbers Before Coding

## 1. GitHub API Calls per Repo

| Data Needed | API Calls (authenticated) | Notes |
|-------------|---------------------------|-------|
| Repo metadata (name, description, stars, language, topics, pushed_at, license, size, default_branch) | 1 | `GET /repos/{owner}/{repo}` |
| README | 1 | `GET /repos/{owner}/{repo}/readme` |
| Dependencies (package.json, requirements.txt, Cargo.toml, go.mod, etc.) | 1-4 | `GET /repos/{owner}/{repo}/contents/{file}` — try common paths |
| Open issues (sample of 10-20) | 1 | `GET /repos/{owner}/{repo}/issues?state=open&per_page=20` |
| **Total per repo** | **4-7 calls** | Average ~5.5 |

### Rate Limits (Authenticated)
- **5,000 requests/hour** per token
- **125,000 requests/day** per token (if sustained)
- With **3 tokens** (rotating): ~375,000 requests/day theoretical

### Corpus Sizing

| Target Repos | Calls/Repo | Total Calls | Days @ 3 tokens (sustained) | Days @ 1 token (realistic, with backoff) |
|--------------|------------|-------------|------------------------------|------------------------------------------|
| 5,000 (Phase 0) | 5.5 | 27,500 | 0.07 | ~0.5 |
| 10,000 | 5.5 | 55,000 | 0.15 | ~1 |
| 25,000 | 5.5 | 137,500 | 0.37 | ~2.5 |
| 50,000 | 5.5 | 275,000 | 0.73 | ~5 |
| 100,000 | 5.5 | 550,000 | 1.47 | ~10 |

**Verdict**: GitHub API is **not the bottleneck** for 50k repos. Even with 1 token and realistic backoff, ~5 days. With 3 tokens rotating, <1 day.

**BUT**: Search API (used for discovery) has **1,000 result limit** per query. To get 50k diverse repos, you need multiple search queries (by language, topic, stars range, created date). That's the real constraint — not rate limits, but *result pagination limits*.

### Recommended Fetch Strategy
```
Phase 0 (5k repos):
  - 5 languages × 1,000 each = 5,000 via Search API (stars:10..1000, per language)
  - No pagination issues, each query returns 1,000 max

Phase 1+ (scale to 50k):
  - Use GitHub Archive / BigQuery public dataset for bulk metadata (no API calls)
  - Hydrate README + deps + issues via API only for repos that pass Scout filter
  - This flips the model: fetch metadata free/cheap, enrich selectively
```

---

## 2. LLM Calls for Archivist (Phase 1 Bottleneck)

### Per-Repo Archivist Call
- 1 call to DeepSeek V4 (NVIDIA NIM) per repo
- Input: README (~2-5k tokens) + deps + issues sample + prompt (~1k) = ~4-7k tokens input
- Output: ~200 tokens JSON

### Free Tier Limits (Current as of 2025)

| Provider | Model | Free Tier Limit | Notes |
|----------|-------|-----------------|-------|
| NVIDIA NIM | DeepSeek V4 | **Unknown / undocumented** | build.nvidia.com — "free for development", no public quota docs. Assume ~1,000-5,000 req/day based on similar tiers |
| Groq | Llama 3.1 70B | **14,400 req/day** (10 req/sec × 86,400 sec, but daily cap ~14k) | Actually: 30 RPM, 14,400 RPD |
| Google AI Studio | Gemini Flash | **1,500 req/day** (free tier) | 1M context, but RPM/RPD limited |
| Cerebras | Various | **~1M tokens/day** | Token-based, not request-based |

### Time to Process Corpus Through Archivist

| Corpus Size | Calls Needed | @ NIM (est 1,000/day) | @ NIM (est 5,000/day) | @ Groq (14,400/day) |
|-------------|--------------|----------------------|----------------------|---------------------|
| 5,000 | 5,000 | 5 days | 1 day | 0.35 days |
| 10,000 | 10,000 | 10 days | 2 days | 0.7 days |
| 25,000 | 25,000 | 25 days | 5 days | 1.7 days |
| 50,000 | 50,000 | 50 days | 10 days | 3.5 days |

**Critical insight**: NIM's actual free quota is **unknown**. If it's ~1,000/day, 50k repos = **50 days**. That's Phase 1 alone = 7+ weeks, not 2 weeks.

### Mitigation Strategies (pick at least 2)

1. **Use Groq for Archivist too** — Llama 3.1 70B is capable enough for classification. 14,400/day = 50k in ~3.5 days. But: Groq has no DeepSeek V4, only Llama/Mistral/Gemma.

2. **Hybrid: Heuristic pre-filter → LLM only for borderline**
   - Rule-based fast filter: README length > 500 chars, has install section, has license, issues/PR ratio < 0.5, not archived
   - Only send "uncertain" repos to LLM (expect 30-50% of corpus)
   - 50k → 15-25k LLM calls

3. **Batch multiple repos per LLM call** — Not clean for classification (context mixing), but possible for "score these 5 repos" with structured output. Risk: quality drop.

4. **Use local embeddings + logistic regression / small classifier** — Train a lightweight model on LLM-labeled data, use for bulk, LLM only for edge cases. Adds ML complexity but solves quota.

5. **Phase 1 target: 10k repos, not 50k** — 10k at 1,000/day = 10 days. Acceptable. Scale later.

---

## 3. Revised Phase 1 Plan (Quota-Aware)

### Option A: Conservative (NIM-only, assume 1k/day)
- Target corpus: **10,000 repos**
- Time: **10-14 days** (with buffer)
- Week 3-4 becomes Week 3-5

### Option B: Hybrid (Recommended)
- **Heuristic pre-filter** (instant, 0 API calls) → drops ~40% (empty, archived, no README, archived)
- **LLM only on remaining 60%** → 6,000 calls for 10k corpus
- Time at 1k/day: **6 days**
- Time at 5k/day: **1.5 days**
- Build eval set first (50 manual labels), validate heuristic precision/recall

### Option C: Groq for Archivist (if Llama 3.1 quality sufficient)
- Test Llama 3.1 70B vs DeepSeek V4 on 50-repo eval set
- If F1 within 5%, use Groq → 14,400/day = no quota worry
- 50k repos in <4 days

---

## 4. Dependency Parsing — Explicit v1 Scope

**v1 handles:**
- Single manifest at repo root: `package.json`, `requirements.txt`/`pyproject.toml`, `Cargo.toml`, `go.mod`, `pom.xml`, `build.gradle`, `composer.json`
- Parse: name, version, dependencies (runtime + dev), scripts (for install test)

**v1 explicitly punts:**
- Monorepos (multiple manifests in subdirs) → skip, mark `deps_parsed: false`
- Lockfiles only (no manifest) → skip
- Uncommon languages (Swift, Zig, etc.) → skip
- Private registry deps → ignore

**Implementation**: Try each known manifest path in order; first match wins. Store parsed JSON in `repos.deps`.

---

## 5. BigQuery — Actual Quota Math

| Resource | Free Tier Limit | Notes |
|----------|-----------------|-------|
| Storage | 10 GB | GitHub public dataset ~3 TB — you query, don't store |
| Query | **1 TB/month** | On-demand analysis |
| GitHub public dataset | `bigquery-public-data.github_repos` | Tables: `repos`, `commits`, `contents`, `languages` |

### Can we get 50k repos metadata free?
```sql
-- Example: 50k repos with metadata
SELECT repo_name, description, language, stars, forks, created_at, pushed_at, license
FROM `bigquery-public-data.github_repos.repos`
WHERE stars BETWEEN 10 AND 5000
  AND fork = FALSE
  AND size > 100
ORDER BY RAND()
LIMIT 50000
```
- Scans ~few GB → well under 1 TB/month
- **Yes, 50k+ is trivial on BigQuery free tier**

### But: BigQuery doesn't have README/deps/issues
- Those still need GitHub API (or `github_repos.contents` table — but that's huge, expensive to scan)
- **Best hybrid**: BigQuery for metadata (free, fast, unlimited), GitHub API for enrichment (README, deps, issues) only on candidates

---

## 5. Ranking Formula — Star Weight Issue

**Current**: `(stars ^ 0.3) * completeness_score * recency_decay * novelty`

**Problem**: Even `stars^0.3` means a 1000-star repo gets 1000^0.3 ≈ **8x** multiplier vs 1-star repo. That's not "dampening" — that's still star-driven.

### Alternatives

| Formula | Star Influence | Notes |
|---------|----------------|-------|
| `completeness_score * novelty * (1 + log10(stars+1)*0.1)` | ~1.3x at 1000 stars | Log dampening, additive not multiplicative |
| `completeness_score * novelty * domain_relative_rank` | Zero | Rank within domain only; stars used only for tiebreak |
| `completeness_score * novelty * (1 / (1 + days_since_last_shown))` | Zero | Pure novelty + quality |
| **Recommended**: `completeness_score * novelty * domain_percentile` | **Zero** | Percentile within domain (0-1); stars only as metadata for display |

**Decision**: Drop star weight from ranking formula entirely. Show stars in UI for context, but don't let them influence sort order. The whole point is surfacing *underrated* repos.

---

## 6. Updated Timeline (Quota-Realistic)

| Phase | Original | Revised (Option B Hybrid) | Notes |
|-------|----------|---------------------------|-------|
| 0: Foundation | 1-2 wks | 1-2 wks | Unchanged — GitHub API not bottleneck |
| 1: Archivist Core | 3-4 wks | **3-5 wks** | +1 wk for heuristic pre-filter + eval set |
| 2: Search Pipeline | 5-7 wks | 6-8 wks | Shifted by +1 wk |
| 3: Domain Clustering | 8-9 wks | 9-10 wks | |
| 4: Resurfacing | 10-11 wks | 11-12 wks | |
| 5: Polish/Deploy | 12-14 wks | **13-15 wks** | **Total: ~15 weeks (3.75 months)** |

---

## 7. Immediate Pre-Coding Checklist

- [ ] **Get NVIDIA NIM access** — verify actual daily quota for DeepSeek V4 (phone verify + test 100 calls)
- [ ] **Test Llama 3.1 70B on Archivist task** — 50-repo eval set, compare F1 vs DeepSeek
- [ ] **Set up BigQuery project** — run test query for 10k repos, confirm scan cost
- [ ] **Create 50-repo manual eval set** — label COMPLETE/MAINTAINED/ABANDONED/DEAD yourself
- [ ] **Write heuristic pre-filter** — test on 1k repos, measure precision/recall vs eval set
- [ ] **Decide: NIM vs Groq for Archivist** — based on above tests

**Only after these 6 items**: start Phase 0 coding.

---

## Summary: What Changed

| Item | Original Plan | Reality-Adjusted |
|------|---------------|------------------|
| Phase 1 corpus target | 50k repos | **10k repos** (scale later) |
| Archivist throughput | "batch analyze" (unsized) | **Heuristic pre-filter + 6k LLM calls = 6 days @ 1k/day** |
| GitHub API bottleneck | Rate limits | **Search API 1k result limit** — use BigQuery for metadata |
| Ranking formula | `stars^0.3 * ...` | **Zero star weight** — `completeness * novelty * domain_percentile` |
| Dependency parsing | "handle all" | **v1: single root manifest only** |
| Total timeline | 14 weeks | **15 weeks** (realistic buffer) |

The plan holds — it just needs these numbers to be honest about Phase 1 duration and the Archivist quota wall.