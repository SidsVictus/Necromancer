# Necromancer: Project Plan

> This file is plan v2, as it stood in September 2026. Every plan version, with what ended it, and plan v4
> (proposed 2026-12-06) are at the end under "Plan versions".

## Overview
A semantic search + proactive resurfacing system for discovering genuinely useful GitHub repositories that are buried by star-count bias and fake stars. Zero budget, free-tier APIs only, hosted models only.

---

## Architecture Summary, plan v2 (Redesigned 2026-09-15, Verified 2026-09-26)

```
┌─────────────────────────────────────────────────────────────────┐
│                        USER INTERFACE                           │
│  ┌─────────────────┐          ┌─────────────────────────────┐   │
│  │  Search CLI     │          │   Feed Generator - home page│   │
│  │  (on-demand)    │          │   (daily batch, editorial)  │   │
│  └────────┬────────┘          └──────────────┬──────────────┘   │
└───────────┼──────────────────────────────────┼──────────────────┘
            │                                  │
            ▼                                  ▼
┌─────────────────────────────────────────────────────────────────┐
│                      SHARED CORE PIPELINE                       │
│  ┌──────────┐  ┌────────┐  ┌───────────┐  ┌──────────┐         │
│  │Interpreter│→│ Scout │→ │ Archivist │→ │ Curator  │         │
│  └──────────┘  └────────┘  └───────────┘  └──────────┘         │
│         (Search)       (Both)         (Resurfacing)              │
└───────────┬──────────────────────────────────┬──────────────────┘
            │                                  │
            ▼                                  ▼
┌─────────────────────────────────────────────────────────────────┐
│                      DATA / INFRASTRUCTURE                       │
│  ┌────────────┐ ┌────────────┐ ┌────────────┐ ┌──────────────┐  │
│  │ Vector DB  │ │  Shown Log │ │  Repo Cache│ │  Cluster/    │  │
│  │ (ChromaDB) │ │  (SQLite)  │ │  (SQLite)  │ │  Domain Map  │  │
│  │            │ │            │ │            │ │  (HDBSCAN)   │  │
│  └────────────┘ └────────────┘ └────────────┘ └──────────────┘  │
└─────────────────────────────────────────────────────────────────┘
```

### Pipeline Flow (REST + GraphQL)

```
GitHub Search API (REST)
    │
    ▼
Tier 1 Heuristic Filter (on REST metadata)
    │  Reject: archived, deprecated
    ▼
GraphQL Fetch (1 point/query)
    │  README + deps + issues
    ▼
Tier 2 Heuristic Filter (on GraphQL response)
    │  Reject: README <100 chars, no deps, WIP
    ▼
LLM Classification (Nemotron 3 Super via NIM primary, Groq backup)
    │  ELIGIBLE vs INELIGIBLE
    ▼
Store in DB + Embed (local sentence-transformers)
```

---

## Component Breakdown

### 1. Data Ingestion Layer ✅ DONE
**Purpose**: Fetch and store repo metadata from GitHub API

**Components**:
- `GitHubClient` - Async httpx wrapper for GitHub REST API
- `RepoFetcher` - Star bucket sampling (10-50, 50-200, 200-1000, 1000-5000)
- `RepoCache` - SQLite storage with all repo fields

**Status**: DONE
- 5,040 repos fetched (Python, JavaScript, TypeScript, Go, Rust, 1,000 each + 40 extra Go)

### 2. GraphQL Fetch Layer ✅ DONE & INTEGRATED
**Purpose**: Efficiently fetch repo details via GraphQL

**Components**:
- `github/graphql_client.py` - Async GraphQL client with pacing
- `gql_query_builder.py` - Language-conditional dependency queries
- 1 point/query (measured, verified)
- 5,000 repos/hour throughput

**Status**: DONE & INTEGRATED
- `fetch_repos.py` now uses GraphQL for detail fetch (replaces 5-12 REST calls)
- 5,040 repos fetched via GraphQL (1,000 points each = 5,040 points)

### 3. Embedding Layer ✅ DONE
**Purpose**: Generate vector embeddings for semantic search

**Components**:
- `LocalEmbeddingProvider` - sentence-transformers/all-MiniLM-L6-v2 (384 dim)
- `EmbeddingPipeline` - ChromaDB persistent client
- `search()` - Vector similarity with metadata filter

**Status**: DONE
- All 5,040 repos embedded
- ChromaDB at data/chroma/

### 4. Domain Clustering ⚠️ PARTIAL
**Purpose**: Dynamic taxonomy from corpus

**Components**:
- `build_domains()` - HDBSCAN clustering
- `store_domains()` - Save to Domain table

**Status**: CODE WRITTEN, 3 domains created
- Needs 5,000+ repos for meaningful clusters
- Now have 5,040 repos: ready for meaningful clustering

### 5. Archivist (Quality Gate) ✅ DONE
**Purpose**: ELIGIBLE vs INELIGIBLE classification

**Components**:
- Heuristic filter (Tier 1 + Tier 2), incl. link-dump short-circuit (2026-09-28):
  GENERATED, skips the LLM, when the README is ≥60% `- [name](url)` bullets **and**
  has ≥50 of them (both gates: nav/plugin lists have a high ratio but few bullets).
  Corpus audit: 13/5,040 flagged (0.26%), all curated lists; 6 false positives
  avoided by the count gate (dprint, hugo-theme-relearn, dolarapi, …)
- Evidence set fed to the LLM (2026-09-28, "option B"): Name, Description, language /
  stars / size / license / created, Topics, Top-level file tree, README link-ratio,
  README[:2000] of N, deps, last-commit-days. Every field is either already in the DB or
  comes from the same GitHub query (file tree + topics ride along on the existing GraphQL
  request = 0 extra points), so richer evidence costs nothing; missing evidence renders as
  "unknown" / "(not fetched)" rather than a fake 0. Batch prompt gets the same fields.
- NIM provider (Nemotron 3 Super): primary
- Groq provider (gpt-oss-120b): backup
- Gemini provider (gemini-3.6-flash): tertiary (unreliable)
- Batch classification support (Groq only)

**Status**: DONE
- 1,520 repos classified (1,476 MAINTAINED, 9 COMPLETE, 18 ABANDONED, 17 DEAD)
- 3,520 repos still UNKNOWN

### 6. Search Pipeline ✅ DONE
**Purpose**: On-demand repo discovery by problem description

**Components**:
- `SearchIntent` - Structured query
- `scout()` - Vector search in ChromaDB
- `filter_eligible()` - COMPLETE + MAINTAINED only
- `curator()` - Rank by similarity score
- CLI: `necromancer search "query"`

**Status**: DONE
- Search CLI working
- Interpreter pass-through (Gemini later)

### 7. Resurfacing Pipeline ⚠️ PARTIAL
**Purpose**: Daily editorial feed

**Components**:
- `get_unshown_pool()` - Filter shown within recycle_days
- `record_shown()` - Log repos shown today
- Feed generator in CLI

**Status**: CODE WRITTEN
- Feed generator working
- Not yet deployed as daily batch
- No GitHub Pages deployment yet

### 8. API / Serving Layer ❌ NOT STARTED
**Purpose**: Expose search and feed to frontend

**Components**:
- FastAPI endpoints
- Static site generation

**Status**: NOT STARTED
- CLI serves as prototype
- API endpoints planned for Phase 3

### 9. Evaluation & Benchmarking ✅ DONE (harness rebuilt 2026-09-27)
**Purpose**: Deterministic, auditable model comparison against a human-labelled ground truth

**Components**:
- `scripts/archivist_benchmark.py`: THE canonical harness: FAIL (timeout/error/unparseable)
  counted as wrong, fixed pacing, per-repo CSV, confusion matrix + per-class P/R/F1,
  expected-class-support check (warns if a class has zero support).
  Binary map: COMPLETE/MAINTAINED = ELIGIBLE, ABANDONED/DEAD/GENERATED = INELIGIBLE;
  secondary metric is 5-way exact-class accuracy (CSV column `correct_5way`)
- `scripts/archivist_benchmark.py --refresh`: snapshot input layer: GraphQL payload cached to
  `data/eval_cache/eval_repos_snapshot.json` so every run scores identical bytes
  (inputs only: predictions are never cached)
- `scripts/draw_benchmark_set.py`: draws the ground-truth set label-blind (seeded, 40 from the
  jar stratified by language × star bucket + 20 stale repos) and emits the HTML labelling form
- `tests/fixtures/eval_repos.json`: human-labelled ground truth (replaces the old AI-drawn set)
- `tests/fixtures/eval_labeling_form.html`: throwaway browser form used to produce it
- **Rubric (5 classes)**: MAINTAINED / COMPLETE → ELIGIBLE; ABANDONED / DEAD / GENERATED →
  INELIGIBLE. GENERATED (added 2026-09-28) = bot-produced link dump / star list with no
  original substance: README link-ratio ≥ 60%, or description says curated/auto-updated list.
  Alive by the clock, but the corpus gains nothing by storing a copy of everyone else's links.
- `utils/readme_stats.py`: link-ratio fingerprint computed locally on the README we already
  hold (0 API calls, 0 GraphQL points); feeds both the labelling sheet and the Archivist prompt
- Evidence parity: each form card shows the same field set the prompt gets (meta strip with
  stars/language/created/pushed/size/license + link-ratio, description, topics, deps,
  top-level file tree, README[:2000] plus the remainder below the fold), so human and model
  judge identical evidence
- `scripts/visualize_pipeline_mpl.py`: Matplotlib+NetworkX static diagrams
- `docs/visualizations/pipeline_flow.html`: D3.js interactive visualization

**Deprecated (deleted 2026-09-27)**: `eval_archivist.py` (dropped UNKNOWN from the denominator)
and `eval_archivist_v2.py` (fixed that, but was fed a hand-picked AI fixture). Its snapshot-cache
idea was ported into `archivist_benchmark.py` before removal.

**Status**: DONE
- Benchmark previously run on all 3 providers: see caveat below
- **Those numbers (Groq 53.7% / NIM 83.3%) were produced by the deprecated harness on an
  AI-drawn fixture whose 57 repos had ZERO overlap with the 5,040-repo corpus. Treat them as
  void; re-run on the human-labelled set for the real numbers.**

---

## Model Assignments (Current 2026-09-26)

| Role | Model | Provider | Free Tier | Status |
|------|-------|----------|-----------|--------|
| Archivist | Nemotron 3 Super | NVIDIA NIM | 40 RPM, no cap | PRIMARY ✅ (429/503 ~4% fail) |
| Archivist backup | gpt-oss-120b | Groq | 200K TPD | BACKUP ✅ (quota reset, batch fails 413/429) |
| Archivist backup | gpt-oss-120b | Cerebras | 1M TPD | BLOCKED ⚠️ (billing) |
| Archivist tertiary | gemini-3.6-flash | Google AI Studio | 1,500 RPD | UNRELIABLE ⚠️ (constant 429/503) |
| Embeddings | all-MiniLM-L6-v2 | Local | Unlimited | PRIMARY ✅ |
| Interpreter | Gemini Flash | Google AI Studio | 1,500 RPD | NOT INTEGRATED |
| Scout | Vector search | ChromaDB | Unlimited | PRIMARY ✅ |
| Curator | Score ranking | Local | Unlimited | PRIMARY ✅ |

---

## Phased Roadmap

### Phase 0: Foundation ✅ DONE
- [x] Set up Python project with pyproject.toml
- [x] GitHub API client with rate limiting + proactive pacing
- [x] SQLite repo cache schema + migrations
- [x] Basic fetcher: pull repos by language with star buckets
- [x] ChromaDB local setup + embedding pipeline (local sentence-transformers)
- [x] Test end-to-end: fetch → embed → vector search

### Phase 1: Archivist Core ✅ DONE
- [x] Implement Archivist classifier with NIM (Nemotron 3 Super)
- [x] Build test set: 50 manually labeled repos
- [x] Iterate prompt until >85% accuracy on test set
- [x] Add dependency parsing (8 manifest formats)
- [x] Add issue fetching + sampling
- [x] Batch analyze initial corpus; persist status to repo cache
- [x] Heuristic pre-filter (Tier 1 + Tier 2)
- [x] GraphQL integration (1 point/query, measured)

### Phase 2: Search Pipeline ✅ DONE
- [x] Interpreter: query → structured intent (pass-through for now)
- [x] Scout: vector search + metadata filter
- [x] Curator: final ranking
- [x] CLI: `necromancer search "async task queue for python"`
- [ ] FastAPI endpoints (not yet needed)

### Phase 3: Domain Clustering ⚠️ IN PROGRESS
- [x] HDBSCAN clustering code written
- [x] DomainNamer: word-based naming (LLM later)
- [x] Persist domain map; assign domain_id to repos
- [ ] Validate: clusters make semantic sense (now have 5K+ repos)
- [ ] LLM naming of clusters

### Phase 4: Resurfacing Pipeline ⚠️ IN PROGRESS
- [x] ShownLog table + recycle logic (180 days)
- [x] Feed generator in CLI
- [ ] Daily batch job (cron)
- [ ] Feed generation (JSON + static HTML)
- [ ] Pagination for domains with many qualified repos

### Phase 5: Polish & Deploy ❌ NOT STARTED
- [ ] Simple frontend (HTMX + Tailwind or static site)
- [ ] Deploy API to Fly.io/Render free tier
- [ ] Deploy static feed to GitHub Pages / Netlify
- [ ] Basic analytics (Plausible/Umami free tier)
- [ ] Feedback loop: user "this helped" → boost signal

---

## Data Models (Actual)

### Repo (SQLite)
```sql
CREATE TABLE repos (
    id INTEGER PRIMARY KEY,
    github_id INTEGER UNIQUE,
    full_name TEXT,
    description TEXT,
    stars INTEGER,
    language TEXT,
    topics TEXT,           -- JSON array
    pushed_at DATETIME,
    created_at DATETIME,
    license TEXT,
    size_kb INTEGER,
    default_branch TEXT,
    archived BOOLEAN,
    readme TEXT,
    deps TEXT,             -- JSON
    embedding_id TEXT,     -- ChromaDB reference
    domain_id INTEGER,     -- FK to domains
    status TEXT,           -- UNKNOWN/COMPLETE/MAINTAINED/ABANDONED/DEAD/GENERATED
    analyzed_at DATETIME,
    fetched_at DATETIME,
    updated_at DATETIME
);
```

### Domains
```sql
CREATE TABLE domains (
    id INTEGER PRIMARY KEY,
    cluster_id INTEGER UNIQUE,
    name TEXT,
    description TEXT,
    repo_count INTEGER,
    created_at DATETIME,
    updated_at DATETIME
);
```

### DailyFeed
```sql
CREATE TABLE daily_feed (
    id INTEGER PRIMARY KEY,
    date DATE,
    domain_id INTEGER,
    repo_id INTEGER,
    rank INTEGER,
    blurb TEXT,
    created_at DATETIME,
    UNIQUE(date, domain_id, repo_id)
);
```

### ShownLog
```sql
CREATE TABLE shown_log (
    repo_id INTEGER PRIMARY KEY,
    domain_id INTEGER,
    shown_date DATE,
    recycle_after_days INTEGER DEFAULT 180,
    created_at DATETIME
);
```

---

## File Structure (Actual)

```
necromancer/
├── pyproject.toml
├── opencode.json
├── create_graphql_report.py
├── src/necromancer/
│   ├── __init__.py
│   ├── config.py              # Settings, API keys
│   ├── cli.py                 # Search + Feed + Status commands
│   ├── db/
│   │   ├── __init__.py
│   │   ├── models.py          # SQLAlchemy models
│   │   └── session.py         # Engine + sessionmaker
│   ├── github/
│   │   ├── __init__.py
│   │   ├── client.py          # Async GitHub REST client
│   │   └── graphql_client.py  # Async GitHub GraphQL client
│   ├── utils/
│   │   ├── __init__.py
│   │   ├── deps.py            # Dependency parsing (8 formats)
│   │   └── heuristic_filter.py # Tier 1 + Tier 2 filter
│   ├── embeddings/
│   │   ├── __init__.py
│   │   └── pipeline.py        # Local sentence-transformers + ChromaDB
│   ├── agents/
│   │   ├── __init__.py
│   │   └── archivist.py       # NIM + Groq + Gemini providers, classification
│   ├── scripts/
│   │   ├── __init__.py
│   │   ├── fetch_repos.py     # Star bucket trawler (uses GraphQL)
│   │   ├── classify_worker.py # Resumable classification worker
│   │   ├── embed_corpus.py    # Batch embedding
│   │   ├── archivist_benchmark.py # Canonical benchmark harness (FAIL=wrong, snapshot inputs)
│   │   ├── draw_benchmark_set.py # Label-blind ground-truth draw + HTML labelling form
│   │   └── visualize_pipeline_mpl.py # Matplotlib visualization
│   ├── clustering/
│   │   ├── __init__.py
│   │   └── cluster.py         # HDBSCAN clustering
│   ├── resurfacing/
│   │   ├── __init__.py
│   │   └── shown_filter.py    # Shown/Recycle filter
│   └── search/
│       ├── __init__.py
│       └── orchestrator.py    # Search pipeline
├── tests/
│   ├── conftest.py
│   ├── unit/
│   │   ├── test_heuristic.py  # 14 tests
│   │   ├── test_archivist.py  # 19 tests
│   │   ├── test_deps.py       # 14 tests
│   │   ├── test_db.py         # 10 tests
│   │   └── test_embeddings.py # 9 tests
│   └── fixtures/
│       ├── eval_repos.json    # Human-labelled ground truth (60 repos)
│       └── eval_labeling_form.html # Throwaway browser form used to label it
├── docs/
│   ├── DETAILED_SUMMARY.txt
│   ├── QUOTA_MATH.md
│   ├── PROJECT_PLAN.md
│   ├── gql_efficiency_final.docx
│   ├── model_comparison_report.docx
│   └── visualizations/
│       ├── pipeline_flow.png
│       ├── pipeline_flow.svg
│       └── pipeline_flow.html
├── data/
│   ├── necromancer.db          # SQLite database
│   ├── chroma/                 # ChromaDB vector store
│   └── classify_checkpoint.json # Classification checkpoint
├── create_graphql_report.py
├── opencode.json
├── pyproject.toml
└── .env
```

---

## Current State (2026-09-26)

### Repos Fetched: 5,040 / 5,000
| Language | Count | Status |
|----------|-------|--------|
| Python | 1,000 | DONE |
| JavaScript | 1,000 | DONE |
| TypeScript | 1,000 | DONE |
| Go | 1,040 | DONE |
| Rust | 1,000 | DONE |

### Classification Status
| Status | Count | % |
|--------|-------|---|
| UNKNOWN | 3,520 | 69.8% |
| MAINTAINED | 1,476 | 29.3% |
| ABANDONED | 18 | 0.4% |
| DEAD | 17 | 0.3% |
| COMPLETE | 9 | 0.2% |

### Embedding Status
- All 5,040 repos embedded
- ChromaDB: data/chroma/

### Domain Status
- 3 domains created (HDBSCAN)
- Now have 5,040 repos: ready for meaningful clustering

### LLM Provider Status
- **NIM (Nemotron 3 Super)**: PRIMARY, works, 40 RPM, no daily cap, but frequent 429/503; slower (~8s/repo)
- **Groq (gpt-oss-120b)**: BACKUP, quota reset, fast (~2.6s/repo) but batch fails at scale (413/429 TPM limit)
- **Gemini (3.6 Flash)**: UNRELIABLE, constant 429/503 at volume, not recommended
- **Cerebras**: BLOCKED, 402 billing required

---

## Classification Benchmark Results (2026-09-26)

> **SUPERSEDED 2026-09-27: DO NOT QUOTE.** Produced on an AI-drawn fixture
> (57 famous repos, **0 overlap** with the 5,040-repo corpus). Ground truth is now
> human-labelled: 60 repos drawn label-blind by `draw_benchmark_set.py`. Re-run
> `archivist_benchmark.py` for real numbers.

Harness: `archivist_benchmark.py` (deterministic, FAIL counted as wrong, fixed pacing)

**Quick Test (10 repos, balanced):**

| Provider | Binary Acc | Binary F1 | 4-way Acc | 4-way F1 | Time |
|----------|------------|-----------|-----------|----------|------|
| Groq (gpt-oss-120b) | 90.0% | 89.0% | 70.0% | 59.8% | 3.2s |
| NIM (Nemotron 3 Super) | 80.0% | 76.2% | 50.0% | 34.8% | 92.5s |

**Full Test (54 repos, 3 fetch failures excluded):**

| Provider | Binary Acc | Binary F1 | 4-way Acc | 4-way F1 | Time | FAIL/UNKNOWN |
|----------|------------|-----------|-----------|----------|------|--------------|
| Groq (gpt-oss-120b) | 53.7% | 47.2% | 37.0% | 28.1% | 187s | 20 (37%), batch 413/429 |
| NIM (Nemotron 3 Super) | 83.3% | 68.6% | 68.5% | 39.5% | 438s | 2 (4%) |

**Key Findings:**
- Groq wins on speed & quick-test accuracy, but batch API fails at scale (413/429 TPM).
- NIM slower (~8s/repo) but reliable (4% FAIL), higher full-test accuracy.
- **NIM 0% COMPLETE recall** on full test (all 7 COMPLETE predicted MAINTAINED), regression.
- Groq over-predicts MAINTAINED; NIM over-predicts ELIGIBLE.
- Gemini 3.6 Flash unusable at volume (constant 429/503).

---

## Next Immediate Actions

### STEP 1: Classify remaining 3,520 UNKNOWN repos
```bash
# Option A: NIM (reliable, slower)
python -m necromancer.scripts.archivist_benchmark --provider nim --model nemotron-3-super-120b --pace 5.0

# Option B: Groq single (fast, but watch 429)
python -m necromancer.scripts.classify_worker --provider groq --pace 2.0 --batch 1
```
Strategy: Use Groq for speed on small batches, NIM for reliability on bulk.
Target: reduce UNKNOWN to <500 before clustering.

### STEP 2: Re-embed with updated statuses
```bash
python -m necromancer.scripts.embed_corpus
```
Time: ~5 minutes (local)

### STEP 3: Rebuild HDBSCAN clusters
```bash
python -c "from necromancer.cli import app; app()" feed
```
Time: ~10 minutes

### STEP 4: Test search + feed end-to-end
```bash
necromancer search "CLI tool for file management"
necromancer feed
```

### STEP 5: Build daily feed + GitHub Pages deployment

---

## Key Design Decisions (DO NOT CHANGE)

1. **Archivist is BINARY**: ELIGIBLE vs INELIGIBLE (primary)
2. **NO age-based rules**: Finished tools != dead
3. **Ranking**: No star weight, the whole point is underrated repos
4. **Domain taxonomy**: DYNAMIC (HDBSCAN), not hardcoded
5. **ShownLog recycle**: 180 days, no padding if pool is short
6. **LLM errors**: FAIL/UNKNOWN status (no silent fallback)
7. **Heuristic**: Only catches obvious cases, everything else → LLM
8. **Embedding provider**: LOCAL sentence-transformers (permanent, not fallback)
9. **Star sampling**: Buckets (10-50, 50-200, 200-1000, 1000-5000), sort=updated
10. **GitHub rate limit**: Per-org, not per-token, pacing not rotation
11. **GraphQL**: 1 point/query (measured, verified)
12. **Pipeline**: REST discovery + GraphQL fetch + heuristic + LLM
13. **FAIL (timeout/error/unparseable) counted as wrong in eval**

---

## Risk Register (Updated 2026-09-26)

| Risk | Likelihood | Impact | Mitigation |
|------|------------|--------|------------|
| **NIM 429/503 rate limiting** | High | Medium | Circuit breaker, exponential backoff, 60s cooldown |
| **Groq batch 413/429 at scale** | High | Medium | Use single calls for bulk; batch only for small sets |
| **Groq TPD cap (200K)** | Medium | Low | Monitor daily usage; switch to NIM if needed |
| **Cerebras billing** | Medium | Low | Not critical: NIM works |
| **GraphQL complexity limit** | Low | Medium | Optimized query (1 point measured) |
| **HDBSCAN poor clusters** | Medium | Medium | Now have 5K+ repos, tune params |
| **Archivist misclassification** | Medium | High | Eval set, prompt iteration, benchmark harness |
| **NIM 0% COMPLETE recall** | Medium | High | Investigate prompt/regression; test on original 50-repo fixture |
| **Small corpus for clustering** | Low (now) | Medium | Have 5K+ repos, proceed with clustering |

---

## Success Metrics (Post-Launch)

| Metric | Target (3 months) | Current (2026-09-26) |
|--------|-------------------|----------------------|
| Daily feed unique visitors | 500+ | N/A |
| Search queries/day | 100+ | N/A |
| Repos in corpus | 50,000+ | 5,040 |
| Domains discovered | 30+ | 3 (need recluster) |
| Archivist accuracy (eval set) | >90% | Binary F1: NIM 68.6%, Groq 47.2% |
| User "this helped" rate | >15% | N/A |

---

*This plan is a living document. Updated 2026-09-26 to reflect full pipeline operational, classification benchmarks, and visualizations.*

---

## Plan versions

Added 2026-12-06. Every version answers the same question in a different way: how does a repo get into the
pool, and what has to happen to it before a person sees it? The old answers stay here so that nobody brings one
back without knowing what ended it.

| Version | Dates | How repos got in | What ended it |
|---------|-------|------------------|---------------|
| v1 | until 2026-09-14 | GitHub search by language and star bucket, sorted by recently updated. Several REST calls per repo for the details. Three tokens in rotation. A loose heuristic, then an LLM on whatever was left. Hard rules: zero budget, no self-hosted models (the laptop GPU is an RTX 3050 with 6 GB). | Cost per repo. The details took several REST calls each, where one GraphQL query fetches the same for 1 point (measured). |
| v2 | 2026-09-15 to 2026-12-04 | The main body of this file. REST search finds, GraphQL fetches, two heuristic tiers with soft signals, then the Archivist. Interpreter, Scout and Curator serve search; the Archivist guards the pool. | Five faults found in the December review. (1) Sorting by recently updated put all 5,040 repos inside the same five days of pushes, so no dormant project could ever be found (decision 9). (2) Soft signals marked live projects DEAD at 95% confidence (decision 7). (3) The benchmark used 57 famous repos picked by an AI, none of them in the corpus, so its scores are void (decisions 13 and 15). (4) Labels did not record which model or prompt made them (decision 14). (5) About 1 in 10 eligible repos was not a software project at all (decision 20). |
| v3 | 2026-12-05 to now | `docs/PROJECT_PLAN.md`. A stratified sample (language, stars, last push), a heuristic that settles only the obvious, kind rules, Archivist prompt v3 with the hold, provenance on every label, a benchmark labelled by a person, one GitHub account, paced. | Nothing yet: it works and it is what runs today. Its limit is scale. Search returns at most 1,000 results per query and allows 30 searches a minute; on 2026-12-06 it took 400 searches to add 800 repos. Fine for a sample of tens of thousands, hopeless for all of GitHub. |
| v4 | adopted 2026-12-06 | Below. Start from a census of every public repo that someone has already compiled, throw most of it out with rules that cost nothing, and spend GitHub calls and model calls only on what survives. | |

## Plan v4: the census funnel (proposed and adopted 2026-12-06, decision 23)

### The aim

Judge every public repo on GitHub, not a sample. GitHub's Octoverse 2025 put public repos at about 395 million,
about 72 million more than a year earlier. At that size, asking GitHub or a model about every repo is out of
reach (the table below shows why), so v4 changes the order of work: take the whole list from data that already
exists, cut it down with free rules, and only then spend.

### What was measured on 2026-12-06

- **ecosyste.ms** tracks 355,588,341 GitHub repos and 38,753,758 owners (its API, `hosts/GitHub`). A lookup of one
  repo answered in 0.6 seconds with: fork, archived, template, mirror_url, size, stargazers_count, forks_count,
  language, pushed_at, created_at, license, topics, tags_count, open_issues_count, and the paths of key files
  (README, changelog, licence, contributing guide). That repo had last been synced 6 days earlier. The data is
  licensed CC BY-SA 4.0, and paid licences with fewer conditions are offered. Where a bulk download lives, and how
  big it is, was not found yet.
- **GH Archive has shrunk.** Size of the 12:00 UTC hour file: 125 MB (2024-12-04), 82 MB (2025-06-04), 87 MB
  (2025-09-03), 30 MB (2025-12-03), 32 MB (2026-03-04), 22 MB (2026-06-03), 2.1 MB (2026-09-02), 4.9 MB
  (2026-11-04), 4.4 MB (2026-12-04). The hour 2026-12-05 12:00 held 3,026 events on 2,567 repos and not one push
  event: pull requests 1,134, issue comments 628, issues 498, reviews 398, stars 161, releases 150, forks 31.
  GitHub changed its events pipeline in October 2025; whether that explains the drop is not established. Either
  way, GH Archive can no longer serve as the list of what exists. At best it is a small hourly hint that
  something happened to a few thousand repos.
- **GitHub GraphQL** costs 1 point per 10 repos (measured on a refresh of 4,937 repos). The allowance is 5,000
  points an hour per account, so the ceiling is 50,000 repos an hour, 1.2 million a day. Today's code sends one
  query at a time and did about 5,000 repos an hour.
- **Archivist models, measured for 24 hours** (`data/throughput/day1`, 2026-12-06 10:20 to 2026-12-07 10:20
  local, all models side by side, the script's ceiling 300 a minute and 16 at once per model). Usable answers
  in the day, with the best and worst hour:
  - Nemotron 3.5 Bolt 351,680 (17,748 and about 5,500), 98% of answers usable, 1 million in 2.8 days.
  - Laguna XS 2.1 106,330 (6,581 and 2,484), 100% usable.
  - Nemotron 3 Nano Omni 80,389 (5,575 and 2,282), 93% usable.
  - Nemotron 3 Ultra 55,280 (2,822 and 1,725), 85% usable; held back by its own slow answers (18.5 s).
  - Gemini Flash-Lite 3.1 and 3.5: about 500 each, Google's cap of 500 a day, reset at 08:00 UTC.
    Gemini 3.6 Flash and 4 Hydrogen: under 20 each, cap 20 a day.
  - No NVIDIA model met a daily cap. Their speed dropped when NVIDIA's service was busy: Bolt ran at about
    17,700 an hour when quiet and fell to between 5,500 and 8,600 in the busiest hours (around 23:00, 01:00
    to 02:00 and 07:00 to 08:00 local). The quiet hours alone would have overstated Bolt's day by about a fifth.
  These hosted numbers are a reference only: NVIDIA's free endpoints are for prototyping, so the bulk pass runs
  on open weights at home (see the local Bolt results below).
- **Storage.** 175 MB for 5,840 repos today: about 30 KB a repo, mostly README text and file trees. The laptop
  has 106 GB free on D.

### Why the v3 order cannot get there

At the rates above, for about 395 million repos:

| Step, done the v3 way | Rate | All public repos |
|-----------------------|------|------------------|
| Find them through search | 2 searches per repo added | Not possible: search caps at 1,000 results per query |
| Fetch details from GitHub | 1.2 million a day at best | About 330 days |
| Ask the fastest model measured | About 420,000 a day | About 2.6 years |
| Store them as today | 30 KB a repo | About 12 TB |

None of these can be bought back with more free accounts. GitHub's terms allow one free account plus one machine
account, and forbid fake accounts and excessive automated bulk activity (decision 10 already says pace, do not
rotate). NVIDIA licenses its free endpoints for prototyping; production use needs a paid licence. Gemini's free
tier stops at 500 requests a day per model.

### The funnel

Five stages. Each sees only what the one before let through, and each costs more per repo than the one before
it. Only stage 4 uses a model.

1. **Census.** Load every public GitHub repo with its basic facts into columnar files (Parquet) on disk,
   queried with DuckDB. No model. The first idea was a bulk download from ecosyste.ms, which holds about 355.6
   million GitHub repos. M1 found no current download and an API that cannot list them all, so where the census
   comes from is open again: see "Results so far" below.
2. **Sieve.** Plain rules over the census columns, run locally. Candidates: forks, mirrors, empty repos (size
   0), repos with no README file, archived repos (already settled by the heuristic, decision 7), and those kind
   rules of decision 20 that need only the name, description and topics (dotfiles, personal sites, link
   catalogues). No star floor (decision 24). Two rules hold here as
   everywhere. Nothing is dropped for being old (decision 2). And a dropped repo is recorded as "not admitted"
   together with the rule that dropped it: a statement about what the pool covers, not a verdict on the repo, so
   a rule can be relaxed later and its repos let in without loading the census again.
3. **Fetch.** The existing GraphQL fetch (`refresh`), fed by the sieve instead of by search: README, file tree,
   issues, releases, commits. The existing heuristic and kind rules then run on the README. Bound by GitHub at
   1.2 million repos a day on one account; the code must send queries in parallel to get near that, inside
   GitHub's secondary limits.
4. **Judge.** Two steps, as decision 12 foresaw for a pool past 50,000. First a small local classifier, trained
   on the Archivist's labels and checked against the human benchmark, settles the repos it is sure of; it runs
   on the laptop. Then the Archivist reads only the repos the classifier is unsure of, with the hold of
   decision 22.
5. **Watch.** Keep the pool current without judging everything again. Each new census download is compared with
   the last one: new repos go through the funnel, repos whose last push, archived flag or README changed go back
   to stage 3, deleted repos are marked gone. GH Archive adds an hourly hint for the few thousand repos it still
   records.

Nothing after stage 4 changes: embeddings, domains, search, daily picks and the site work on the pool as they do
in v3.

### How long it would take

Stages 1 and 2 are a download and some SQL; they cost disk and hours, not quota. Stages 3 and 4 grow with S, the
number of repos the sieve lets through, and S is the number nobody knows yet (step M2 below measures it).

| Survivors (S) | Stage 3 at 1.2 million a day | Stage 4 if every survivor went to the model at 420,000 a day |
|---------------|------------------------------|---------------------------------------------------------------|
| 1 million | Under 1 day | 2.4 days |
| 10 million | 8.3 days | 24 days |
| 50 million | 42 days | 119 days |

The local classifier divides the last column by the share it cannot settle. The day run's final numbers will
replace the 420,000.

### Where each stage runs

- **Census and sieve:** the laptop. DuckDB reads hundreds of millions of rows from Parquet on an ordinary
  machine; the files need disk (106 GB free on D today; the size depends on the source chosen after M1).
- **Fetch:** anywhere. It waits on GitHub, not on the machine, and it resumes, so it can run in chunks.
- **Judge:** depends on the budget decision. The local classifier runs on the laptop.
- **Watch:** a small daily job, fit for a scheduled GitHub Actions run once the pool database is kept somewhere
  other than the repo (it is already past GitHub's 100 MB file limit).

### Measure before building

Same rule as for the model choice: numbers first.

- **M1.** Find the ecosyste.ms bulk download: where, how big, how fresh, which columns, on what terms. If there
  is none, ask them, or price their paid licence.
- **M2.** Draw 10,000 random GitHub repos from the census (or from GitHub's list of public repos at random
  starting points) and count what each sieve rule removes. That gives S for every set of rules and every star
  floor.
- **M3.** Coverage and freshness: look up the 5,840 repos already in the pool in ecosyste.ms. How many are there,
  and how far behind GitHub are its stars and last push?
- **M4.** One full day of GH Archive (24 files): events, distinct repos, event types. Settles whether push events
  are gone for good.
- **M5.** The model day run, already going. Then a solo hour for Bolt with a higher ceiling, if its real limit
  matters.
- **M6.** Parallel GraphQL: how fast stage 3 can go on one account before GitHub's secondary limits push back.

### Results so far

**M1, done 2026-12-06.** ecosyste.ms cannot be the census on its free terms.

- *The download is three years old.* The newest repos dump is dated 2023-08-30: about 168.6 million repos,
  226.8 GB compressed, marked CC BY on its page. It has none of the repos made since, which is nearly half of
  today's, and it is larger than the 106 GB free on D. The current dump (2026-02-05) lists packages, not repos.
- *The API cannot replace it.* Read from ecosyste.ms's own server code (github.com/ecosyste-ms/repos) and then
  tested:
  - The repo listing returns at most 1,000 a page and stops at page 100, so one filter yields 100,000 repos.
  - It sorts by name only and ignores any other sort.
  - It can filter by fork, archived and "created after" or "updated after", but has no upper bound, so time
    windows cannot be cut.
  - "Created after" with a date near today times out on their side after 15 seconds (HTTP 500), so even "what
    appeared since yesterday" cannot be asked, and Watch cannot run on it.
  - The names-only listing allows 10,000 a page, with the same 100-page cap and the same timeouts.
- *Single lookups work:* 5,000 an hour per address without a key, about 2 seconds each. ecosyste.ms can check a
  repo it is told about; it cannot say which repos exist.

**GitHub's own list, measured the same day while drawing the M2 sample.** `GET /repositories?since=` lists every
public repo in id order, 100 a call, with name, owner and fork flag. The newest id is about 1,485,571,197. On 100
random pages the density was 0.358 repos per id, which puts the public list at about 532 million (plus or minus
20 million). 28.1% are forks (weighted, see M2), leaving about 383 million that are not, in line with
Octoverse's 395 million. Listing all of it is about 5.3 million calls: 44 days at 5,000 calls an hour on one
account.

So stage 1 needs a source, and this is a decision for the owner:

- **Ask ecosyste.ms** for a current repos dump on their free terms. Paid access and paid licences are ruled out
  by decision 25.
- **Use GitHub as its own census.** List with `/repositories?since=`, then take the facts with GraphQL `nodes`,
  which looks repos up by id in batches (M2 measures its cost). GitHub's Acceptable Use Policies, section 7,
  let researchers and archivists use public information and say that collecting through the API is not
  scraping. Section 4 forbids "excessive automated bulk activity". Six weeks at the hourly limit is worth asking
  GitHub about first, or running well under the limit for longer.

**M2, done 2026-12-06.** 10,000 public repos from 100 random points in GitHub's list, with GitHub's own facts
for 9,978 of them (22 were deleted between listing and lookup). A page that starts at a random point lands in
sparse stretches of ids more often, so each repo is weighted by the density of its page.
Tool: `tools/checks/measure_census.py`, output in `data/census_probe/`.

| Rule, in funnel order | Removes on its own | Left after it and the rules above | Repos left, of about 532M |
|---|---|---|---|
| Fork | 28.1% | 71.9% | 382.5M |
| Mirror | 0.0% | 71.9% | 382.5M |
| Archived | 0.8% | 71.2% | 378.9M |
| Disabled or locked | 0.0% | 71.2% | 378.9M |
| Empty (size 0) | 12.5% | 58.9% | 313.3M |
| No README file | 23.6% | 38.2% | 203.1M |
| Kind rules that need no README | 2.5% | 37.2% | 198.2M |

- **S under these rules is about 198 million.** 91.8% of public repos have no stars at all. With no star floor
  (decision 24) that changes nothing; it shows how much a floor would have cut.
- At that S, stage 3 at 1.2 million a day takes about 165 days, and stage 4, if every survivor went to the model
  at 420,000 a day, about 470 days. The local classifier and any further sieve rules are what bring that down.
- **Candidate rules, not adopted**, each measured on the survivors: last push within a day of creation would
  remove 52%; under 50 KB, 36%; no description and no topics, 56%. Repos failing all three at once are 13% of
  the survivors. Each rule would also drop real projects (a finished project uploaded in one push, a small
  script, a repo whose README says everything). The owner decides.
- **The facts lookup is cheap.** 128 GraphQL points for 10,000 repos, so one account's points allow about
  390,000 repos an hour. One query at a time it ran at about 22,000 an hour, so speed comes from parallel
  queries (M6), not from points. With GitHub as the census, the facts for the 383 million that are not forks
  would take about 41 days of points on one account, alongside the 44 days of listing, which uses a separate
  budget.

**M3, done 2026-12-06.** Every sampled repo, and every repo in the pool, looked up in ecosyste.ms (15,840
lookups at about 3,900 an hour, inside their 5,000).

- *Random public repos:* ecosyste.ms knows 55.1% of them, and 64.9% of those that pass the sieve. So about a
  third of what Necromancer is looking for is missing from it.
- *How fresh:* for the random repos it does know, the median time since it last refreshed one is 768 days (90th
  percentile 1,369). Last-push dates still match GitHub on the same day for 89.5%, because most random repos
  have not been pushed since.
- *The pool, which is better-known work:* 99.0% found (5,778 of 5,839). Stars within 10% (or 2) of GitHub's
  for 91.9%, median gap 1. Last push behind GitHub by a median of 4.3 days, 90th percentile 43.9 days. The
  archived flag disagrees for 16 repos.
- *Its facts agree with GitHub's* on fork (99.9%), archived (99.5%), empty (98.6%) and the kind rules (100%).
  Its README flag does not (90.5%): it misses READMEs GitHub has, so the README rule must use GitHub's facts.

**What M1 to M3 settle.** ecosyste.ms is good for repos people already know about and poor for the buried ones,
which are the point of the project. It cannot be the census. GitHub's own list is complete, free and measured:
44 days to list, about 41 days of points for the facts, running side by side. The census source is therefore
GitHub itself, once GitHub has been asked whether a run this size is welcome. Survivors under today's rules:
about 198 million.

**Bolt on the owner's laptop, first run, 2026-12-06.** Decision 25 rules out paying, and NVIDIA's free
endpoints are for prototyping, so stage 4 has to run on open weights at home. Setup in `tools/local/`
(llama.cpp b11459 with CUDA, NVIDIA's 4-bit Bolt file, an RTX 3050 laptop GPU with 6 GB); measured with
`tools/checks/measure_local.py` on 200 pool repos, 4 at a time:

- 1,611 repos an hour, about 38,700 a day; 199 of 200 answers usable; 3.7 GB of GPU memory at most.
- Show or hide agrees with NVIDIA's hosted Bolt on 98.0% of repos, as close as hosted Bolt and hosted Laguna
  are to each other (also 98.0%). The status differs more (86.4%), mostly hosted COMPLETE against local
  MAINTAINED, both of which mean show it.
- 8 at once instead of 4: 1,695 repos an hour (5% more, within noise), each answer twice as slow, show or hide
  agreement unchanged at 98.0%. The card is full at 4.
- About 1,140 of each prompt's roughly 2,000 tokens are the same instructions for every repo, and at first
  none were reused: Bolt is built on Gemma 4 (architecture `gemma4`), whose sliding-window layers keep only
  the last 512 tokens, so llama.cpp drops a longer shared opening unless started with `--swa-full`.
- With `--swa-full`, 4 at once: 42% of prompt tokens came from cache and reading time fell by about a third,
  yet 1,641 repos an hour (2% more, within noise), 4.1 GB of GPU memory. So reading was not the limit: the
  server reads prompts in the same steps in which other slots write, and its reading-time counters overlap
  the writing.
- Writing is the limit. 23,643 tokens written in 434 seconds is 54 a second across 4 slots, against 39 for one
  answer alone (and 58 at 8 slots): batching adds little on this card. At about 120 tokens an answer that is
  2.2 seconds a repo, which is the measured rate.
- NVIDIA's DFlash drafter (settings from the model card, up to 7 tokens guessed ahead) makes it slower here:
  4 at once 1,068 repos an hour (35% fewer), one at a time 590, GPU memory 5.9 of 6 GB. Only 25% of guessed
  tokens were kept (1.8 of 7 per guess), and on a card that is already busy, checking wrong guesses costs
  more than right ones save. Switched off.
- So this laptop's ceiling with today's answers is about 1,600 to 1,700 repos an hour, 40,000 a day, plain
  settings (4 at once, nothing extra). The one free lever left on the laptop is shorter answers in the bulk
  pass: status and kind only, with summary, category and audience asked later for the repos that will be
  shown. A prompt change, so the owner's call; untested.
- Kaggle (free, 2 Tesla T4 cards, 30 GPU hours a week; `tools/checks/measure_kaggle.py`,
  `tools/kaggle/run_bolt.py`, same 200 requests, same llama.cpp build in its Linux CUDA 12.8 version, one
  server per card). A first run got no GPU and no internet: Kaggle grants both only to phone-verified
  accounts and otherwise runs the session on CPU without saying so. After verification, 2026-12-06:
  4 at once per card, 2,778 repos an hour; 8 per card, 2,955. Show or hide agrees with hosted Bolt 98.0%
  and 99.0%. Each T4 is a little slower than the laptop's card (about 1,400 to 1,500 an hour against 1,611),
  so the pair is about 1.8 times the laptop, not the 3 to 4 times estimated from the cards' specifications.
  At 30 hours a week that is about 85,000 repos a week, against about 270,000 for the laptop running
  nonstop: Kaggle adds about a third, for free, and the laptop stays the main machine.
- At this rate the laptop judges about 1.2 million repos a month. For S of 198 million the local classifier is
  not optional: Bolt's job becomes labelling a training set and judging only what the classifier is unsure of.

### Decisions this needs

1. **A star floor at the sieve, or none.** Decided 2026-12-06 by the owner: none (decision 24). Repos with no
   stars are resurfaced like any other, so S is set by the other sieve rules alone.
2. **Budget.** Decided 2026-12-06 by the owner: nothing is paid for (decision 25). Stage 4 therefore runs on
   open weights on the owner's machine (Bolt, set up in `tools/local/`), on free tiers whose terms allow it,
   and on a local classifier good enough that the Archivist reads as little as possible. The census source has
   to be free too: GitHub's own list, or ecosyste.ms on its free terms.
3. **Licence of the census data.** ecosyste.ms data is CC BY-SA 4.0. Building the pool on it may oblige the
   collection to be shared on the same terms, which clashes with decision 17 (the collection is not licensed).
   Options: share the collection under CC BY-SA; use ecosyste.ms only as a list of names and fetch every fact
   from GitHub (whether that is enough is a question for a lawyer); or buy a less restrictive licence. A lawyer
   is already needed for the contributor terms.
4. **What text is kept.** 30 KB a repo is fine for thousands and too much for tens of millions. Likely answer:
   keep README text until the repo is judged, then keep the verdict, the reason, the summary and the embedding.

### What this means for the agents

In this plan Interpreter, Scout and Curator are the search side. The Interpreter turns a person's search words
into a query, the Scout finds matching repos in the pool, and the Curator ranks them. None of them works on
intake, so the census replaces none of them. What it replaces is v3's discovery step, the sampler and GitHub
search, which was code, not an agent. In the v4 funnel only stage 4 needs a model; stages 1, 2, 3 and 5 are plain
code. How many agents there are, and which of them need a model at all, is the next decision, to be taken once
this structure is agreed.

### What v4 keeps from v3

Everything after intake. The sampler keeps one job, the benchmark draw, and even there a random draw from the
census would be fairer than search and could replace it.