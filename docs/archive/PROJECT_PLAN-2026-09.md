# Necromancer — Project Plan

## Overview
A semantic search + proactive resurfacing system for discovering genuinely useful GitHub repositories that are buried by star-count bias and fake stars. Zero budget, free-tier APIs only, hosted models only.

---

## Architecture Summary (Redesigned 2026-09-15, Verified 2026-09-26)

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
- 5,040 repos fetched (Python, JavaScript, TypeScript, Go, Rust — 1,000 each + 40 extra Go)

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
- Now have 5,040 repos — ready for meaningful clustering

### 5. Archivist (Quality Gate) ✅ DONE
**Purpose**: ELIGIBLE vs INELIGIBLE classification

**Components**:
- Heuristic filter (Tier 1 + Tier 2), incl. link-dump short-circuit (2026-09-28):
  GENERATED, skips the LLM, when the README is ≥60% `- [name](url)` bullets **and**
  has ≥50 of them (both gates — nav/plugin lists have a high ratio but few bullets).
  Corpus audit: 13/5,040 flagged (0.26%), all curated lists; 6 false positives
  avoided by the count gate (dprint, hugo-theme-relearn, dolarapi, …)
- Evidence set fed to the LLM (2026-09-28, "option B"): Name, Description, language /
  stars / size / license / created, Topics, Top-level file tree, README link-ratio,
  README[:2000] of N, deps, last-commit-days. Every field is either already in the DB or
  comes from the same GitHub query (file tree + topics ride along on the existing GraphQL
  request = 0 extra points), so richer evidence costs nothing; missing evidence renders as
  "unknown" / "(not fetched)" rather than a fake 0. Batch prompt gets the same fields.
- NIM provider (Nemotron 3 Super) — primary
- Groq provider (gpt-oss-120b) — backup
- Gemini provider (gemini-3.6-flash) — tertiary (unreliable)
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
- `scripts/archivist_benchmark.py` — THE canonical harness: FAIL (timeout/error/unparseable)
  counted as wrong, fixed pacing, per-repo CSV, confusion matrix + per-class P/R/F1,
  expected-class-support check (warns if a class has zero support).
  Binary map: COMPLETE/MAINTAINED = ELIGIBLE, ABANDONED/DEAD/GENERATED = INELIGIBLE;
  secondary metric is 5-way exact-class accuracy (CSV column `correct_5way`)
- `scripts/archivist_benchmark.py --refresh` — snapshot input layer: GraphQL payload cached to
  `data/eval_cache/eval_repos_snapshot.json` so every run scores identical bytes
  (inputs only — predictions are never cached)
- `scripts/draw_benchmark_set.py` — draws the ground-truth set label-blind (seeded, 40 from the
  jar stratified by language × star bucket + 20 stale repos) and emits the HTML labelling form
- `tests/fixtures/eval_repos.json` — human-labelled ground truth (replaces the old AI-drawn set)
- `tests/fixtures/eval_labeling_form.html` — throwaway browser form used to produce it
- **Rubric (5 classes)**: MAINTAINED / COMPLETE → ELIGIBLE; ABANDONED / DEAD / GENERATED →
  INELIGIBLE. GENERATED (added 2026-09-28) = bot-produced link dump / star list with no
  original substance: README link-ratio ≥ 60%, or description says curated/auto-updated list.
  Alive by the clock, but the corpus gains nothing by storing a copy of everyone else's links.
- `utils/readme_stats.py` — link-ratio fingerprint computed locally on the README we already
  hold (0 API calls, 0 GraphQL points); feeds both the labelling sheet and the Archivist prompt
- Evidence parity: each form card shows the same field set the prompt gets (meta strip with
  stars/language/created/pushed/size/license + link-ratio, description, topics, deps,
  top-level file tree, README[:2000] plus the remainder below the fold), so human and model
  judge identical evidence
- `scripts/visualize_pipeline_mpl.py` — Matplotlib+NetworkX static diagrams
- `docs/visualizations/pipeline_flow.html` — D3.js interactive visualization

**Deprecated (deleted 2026-09-27)**: `eval_archivist.py` (dropped UNKNOWN from the denominator)
and `eval_archivist_v2.py` (fixed that, but was fed a hand-picked AI fixture). Its snapshot-cache
idea was ported into `archivist_benchmark.py` before removal.

**Status**: DONE
- Benchmark previously run on all 3 providers — see caveat below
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
- Now have 5,040 repos — ready for meaningful clustering

### LLM Provider Status
- **NIM (Nemotron 3 Super)**: PRIMARY — works, 40 RPM, no daily cap, but frequent 429/503; slower (~8s/repo)
- **Groq (gpt-oss-120b)**: BACKUP — quota reset, fast (~2.6s/repo) but batch fails at scale (413/429 TPM limit)
- **Gemini (3.6 Flash)**: UNRELIABLE — constant 429/503 at volume, not recommended
- **Cerebras**: BLOCKED — 402 billing required

---

## Classification Benchmark Results (2026-09-26)

> **SUPERSEDED 2026-09-27 — DO NOT QUOTE.** Produced on an AI-drawn fixture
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
| Groq (gpt-oss-120b) | 53.7% | 47.2% | 37.0% | 28.1% | 187s | 20 (37%) — batch 413/429 |
| NIM (Nemotron 3 Super) | 83.3% | 68.6% | 68.5% | 39.5% | 438s | 2 (4%) |

**Key Findings:**
- Groq wins on speed & quick-test accuracy, but batch API fails at scale (413/429 TPM).
- NIM slower (~8s/repo) but reliable (4% FAIL), higher full-test accuracy.
- **NIM 0% COMPLETE recall** on full test (all 7 COMPLETE predicted MAINTAINED) — regression.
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
3. **Ranking**: No star weight — the whole point is underrated repos
4. **Domain taxonomy**: DYNAMIC (HDBSCAN), not hardcoded
5. **ShownLog recycle**: 180 days, no padding if pool is short
6. **LLM errors**: FAIL/UNKNOWN status (no silent fallback)
7. **Heuristic**: Only catches obvious cases, everything else → LLM
8. **Embedding provider**: LOCAL sentence-transformers (permanent, not fallback)
9. **Star sampling**: Buckets (10-50, 50-200, 200-1000, 1000-5000), sort=updated
10. **GitHub rate limit**: Per-org, not per-token — pacing not rotation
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
| **Cerebras billing** | Medium | Low | Not critical — NIM works |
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