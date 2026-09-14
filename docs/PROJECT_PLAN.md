# Necromancer — Project Plan

## Overview
A semantic search + proactive resurfacing system for discovering genuinely useful GitHub repositories that are buried by star-count bias and fake stars. Zero budget, free-tier APIs only, hosted models only.

---

## Architecture Summary

```
┌─────────────────────────────────────────────────────────────────┐
│                        USER INTERFACE                           │
│  ┌─────────────────┐          ┌─────────────────────────────┐  │
│  │  Search Feature │          │   Resurfacing Feature       │  │
│  │  (on-demand)    │          │   (daily batch, editorial)  │  │
│  └────────┬────────┘          └──────────────┬──────────────┘  │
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
│  │ (Chroma/   │ │  (SQLite)  │ │  (JSON/    │ │  Domain Map  │  │
│  │  Qdrant)   │ │            │ │   SQLite)  │ │  (HDBSCAN)   │  │
│  └────────────┘ └────────────┘ └────────────┘ └──────────────┘  │
└─────────────────────────────────────────────────────────────────┘
```

---

## Component Breakdown

### 1. Data Ingestion Layer
**Purpose**: Fetch and store repo metadata from GitHub API

**Components**:
- `GitHubClient` - Wrapper around GitHub REST API (with rate limit handling)
- `RepoFetcher` - Bulk fetches repos by language, stars, topics, or search queries
- `RepoCache` - Local storage (SQLite) to avoid re-fetching; stores: id, full_name, description, stars, language, topics, pushed_at, created_at, license, size, default_branch

**Decisions needed early**:
- Source of repo corpus: GitHub Search API (1000 result limit), BigQuery public dataset, or periodic crawl of trending/language-specific
- Initial bootstrap: Start with ~50k repos across diverse languages/topics
- Update frequency: Weekly incremental fetch for new/updated repos

### 2. Embedding Layer
**Purpose**: Generate vector embeddings for semantic search and clustering

**Components**:
- `EmbeddingProvider` - Abstract interface (swap models easily)
- `Qwen3Embedding` / `EmbeddingGemma` implementation via free APIs
- `EmbeddingPipeline` - Batch processes repos, stores in Vector DB

**Model assignments** (free-tier):
- Primary: Qwen3-Embedding-0.6B (via NVIDIA NIM or similar)
- Fallback: EmbeddingGemma-300M

**Vector DB**: Chroma (local, file-based) or Qdrant (local Docker)
- Collection: `repo_embeddings` with metadata (repo_id, domain_id, status)

### 3. Domain Clustering (Batch Job)
**Purpose**: Dynamic taxonomy from corpus — runs periodically (weekly)

**Components**:
- `ClusterEngine` - HDBSCAN wrapper with configurable params
- `DomainNamer` - LLM reads sample READMEs per cluster → human label
- `DomainMapper` - Persists cluster_id → domain_name, repo_id → domain_id

**HDBSCAN params** (tunable):
- `min_cluster_size=15` (drop noise = label -1)
- `metric='euclidean'` (or cosine)
- `min_samples=5`

**Schedule**: Weekly batch job (re-cluster as corpus grows)

### 4. Archivist (Completeness Classifier) — SHARED CORE
**Purpose**: Judge if a repo is COMPLETE/MAINTAINED/ABANDONED/DEAD — NOT based on commit recency alone

**Input**: README, dependencies (package.json/requirements.txt/Cargo.toml), last_commit_days, open_issues sample

**Output**: `{status: "COMPLETE|MAINTAINED|ABANDONED|DEAD", reason: "..."}`

**Eligibility rule**: Only COMPLETE + MAINTAINED pass

**Model**: DeepSeek V4 via NVIDIA NIM (build.nvidia.com) — free, phone verify required

**Prompt strategy** (few-shot with examples):
```
Classify: COMPLETE (finished, scope-bound, no TODOs, working install)
         MAINTAINED (active, recent commits fixing bugs)
         ABANDONED (half-built, unresolved bugs, broken install)
         DEAD (empty, spam, archived, no substance)
```

### 5. Search Pipeline (On-Demand)

**Agents in sequence**:
1. **Interpreter** (Gemini Flash) — User query → structured intent
   - Output: `{problem: "...", constraints: [...], must_have: [...], nice_to_have: [...], exclude: [...]}`
   
2. **Scout** (Llama 3.1 / gpt-oss-120b via Groq) — Fast vector search + metadata filter
   - Input: intent + vector DB
   - Output: ~100-200 candidate repo_ids (top-k by embedding similarity + keyword filters)
   
3. **Archivist** (DeepSeek V4) — Deep read each candidate
   - Parallelizable but rate-limited; process in batches of 10-20
   - Drop DEAD/ABANDONED
   
4. **Curator** (DeepSeek V4 or BGE-reranker) — Final ranking
   - Input: eligible repos + original intent
   - Output: Ranked list with explanations

### 6. Resurfacing Pipeline (Daily Batch)

**Flow**:
```
Daily Cron (00:00 UTC)
    │
    ▼
Pick today's domain (round-robin or priority-based)
    │
    ▼
Get all repos in domain → Archivist filter (COMPLETE/MAINTAINED only)
    │
    ▼
Exclude already-shown (check ShownLog, recycle_after_days=180)
    │
    ▼
Rank by: (stars ^ 0.3) * (completeness_score) * (recency_decay) * novelty
    │
    ▼
Select top-N (no fixed N — show all qualified, paginate if >20)
    │
    ▼
Generate editorial blurb per repo (LLM summary)
    │
    ▼
Store as DailyFeed + update ShownLog
    │
    ▼
Serve via API / static site
```

**ShownLog** (SQLite):
```sql
CREATE TABLE shown_log (
    repo_id INTEGER PRIMARY KEY,
    domain_id INTEGER,
    shown_date DATE,
    recycle_after_days INTEGER DEFAULT 180
);
```

### 7. API / Serving Layer
**Purpose**: Expose search and feed to frontend

**Endpoints**:
- `POST /search` — `{query: string} → {results: [...]}`
- `GET /feed?date=YYYY-MM-DD&domain=xxx` — Daily feed
- `GET /feed/domains` — List available domains
- `GET /repo/:id` — Repo detail (cached analysis)

**Framework**: FastAPI (Python) or Hono (TypeScript) — lightweight, free to deploy on Fly.io/Render free tier

---

## Data Models

### Repo (SQLite cache)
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
    readme TEXT,           -- cached
    deps TEXT,             -- JSON: parsed dependencies
    embedding_id TEXT,     -- vector DB reference
    domain_id INTEGER,     -- FK to domains
    status TEXT,           -- COMPLETE/MAINTAINED/ABANDONED/DEAD/UNKNOWN
    analyzed_at DATETIME
);
```

### Domains
```sql
CREATE TABLE domains (
    id INTEGER PRIMARY KEY,
    cluster_id INTEGER,
    name TEXT,             -- e.g. "CLI Productivity Tools"
    description TEXT,      -- LLM-generated
    repo_count INTEGER,
    created_at DATETIME,
    updated_at DATETIME
);
```

### Daily Feed
```sql
CREATE TABLE daily_feed (
    id INTEGER PRIMARY KEY,
    date DATE,
    domain_id INTEGER,
    repo_id INTEGER,
    rank INTEGER,
    blurb TEXT,            -- editorial summary
    created_at DATETIME
);
```

---

## Model Assignments (Locked In)

| Role | Model | Provider | Free Tier |
|------|-------|----------|-----------|
| Interpreter | Gemini Flash | Google AI Studio | ✓ No card |
| Scout | Llama 3.1 70B / gpt-oss-120b | Groq | ✓ No card, fastest |
| Archivist | DeepSeek V4 | NVIDIA NIM | ✓ Phone verify |
| Curator | DeepSeek V4 (reuse) or BGE-reranker | NVIDIA NIM / Local | ✓ |
| Embeddings | Qwen3-Embedding-0.6B | NVIDIA NIM / Local | ✓ |
| Fallback | Gemini Flash (1M ctx) | Google AI Studio | ✓ |
| High-volume | Cerebras | Cerebras | ✓ ~1M tokens/day |

**OpenRouter** (14 free models, 50 req/day) — backup only

---

## Phased Roadmap

### Phase 0: Foundation (Week 1-2) — "Make it run"
- [ ] Set up Python project with uv/poetry
- [ ] GitHub API client with rate limiting + token rotation
- [ ] SQLite repo cache schema + migrations
- [ ] Basic fetcher: pull 5k repos by language (Python, JS, Go, Rust, TS)
- [ ] Chroma/Qdrant local setup + embedding pipeline (Qwen3)
- [ ] Test end-to-end: fetch → embed → vector search

### Phase 1: Archivist Core (Week 3-4) — "The quality gate"
- [ ] Implement Archivist classifier with DeepSeek V4
- [ ] Build test set: 50 manually labeled repos (COMPLETE/MAINTAINED/ABANDONED/DEAD)
- [ ] Iterate prompt until >85% accuracy on test set
- [ ] Add dependency parsing (package.json, requirements.txt, Cargo.toml, go.mod)
- [ ] Add issue fetching + sampling
- [ ] Batch analyze initial corpus; persist status to repo cache

### Phase 2: Search Pipeline (Week 5-7) — "On-demand discovery"
- [ ] Interpreter: query → structured intent (Gemini Flash)
- [ ] Scout: vector search + metadata filter (Groq)
- [ ] Curator: final ranking (DeepSeek V4)
- [ ] Orchestrator: chain all 4 agents
- [ ] FastAPI endpoints + basic error handling
- [ ] Simple CLI for testing: `necromancer search "async task queue for python"`

### Phase 3: Domain Clustering (Week 8-9) — "Dynamic taxonomy"
- [ ] HDBSCAN clustering on full corpus embeddings
- [ ] DomainNamer: LLM labels clusters from sample READMEs
- [ ] Persist domain map; assign domain_id to repos
- [ ] Validate: clusters make semantic sense, noise < 20%

### Phase 4: Resurfacing Pipeline (Week 10-11) — "Daily editorial feed"
- [ ] ShownLog table + recycle logic (180 days)
- [ ] Daily batch job: pick domain → filter → rank → select → blurb
- [ ] Feed generation (JSON + static HTML for free hosting)
- [ ] Pagination for domains with many qualified repos

### Phase 5: Polish & Deploy (Week 12-14) — "Real users"
- [ ] Simple frontend (HTMX + Tailwind or static site)
- [ ] Deploy API to Fly.io/Render free tier
- [ ] Deploy static feed to GitHub Pages / Netlify
- [ ] Basic analytics (Plausible/Umami free tier)
- [ ] Feedback loop: user "this helped" → boost signal

---

## Early Decisions Needed

| Decision | Options | Recommendation |
|----------|---------|----------------|
| **Vector DB** | Chroma (Python-native, file-based) vs Qdrant (Docker, more features) | **Chroma** — simpler, no Docker needed |
| **Repo corpus source** | GitHub Search API (limited) vs BigQuery (full, complex) vs Hybrid | **Hybrid**: Start with Search API for bootstrap, plan BigQuery later |
| **Language for backend** | Python (ML ecosystem) vs TypeScript (frontend alignment) | **Python** — better LLM/embedding libs, easier for data pipeline |
| **Scheduler** | APScheduler (in-process) vs cron + separate worker | **cron + worker** — more reliable, separable |
| **Frontend** | HTMX + Jinja2 (server-rendered) vs React/Vue (SPA) | **HTMX** — zero build, free hosting, simpler |
| **ShownLog recycle window** | 90 / 180 / 365 days | **180 days** — balances freshness vs backlog depth |

---

## Risk Register & Mitigations

| Risk | Likelihood | Impact | Mitigation |
|------|------------|--------|------------|
| **API rate limits** (GitHub, LLM providers) | High | High | Token rotation, exponential backoff, local caching, batch requests |
| **LLM provider drops free tier** | Medium | High | Multi-provider abstraction; always have 2 fallbacks per role |
| **Embedding quality insufficient** | Medium | High | Test multiple models; hybrid: embeddings + keyword (BM25) |
| **Clustering produces garbage domains** | Medium | Medium | Tune HDBSCAN params; manual review first 3 runs; allow merge/split |
| **Archivist misclassifies frequently** | Medium | High | Build labeled eval set; iterate prompts; add few-shot examples |
| **Corpus too small for good clustering** | High (early) | Medium | Start with 10k+ repos; supplement with BigQuery/topics API |
| **No users / no feedback loop** | High | Medium | Launch feed publicly first (SEO); search as bonus; Dogfood heavily |
| **Legal / ToS issues (GitHub data)** | Low | High | Respect robots.txt; cache only public data; add attribution; no full code storage |
| **Compute costs (local embedding)** | Low | Low | Use hosted free APIs; local only if absolutely needed |

---

## Bootstrap Strategy (Zero Users)

1. **Build the feed first** — It's a public artifact (static site) that gets SEO traffic
2. **Publish daily feeds to GitHub Pages** — Zero cost, indexable
3. **Submit to newsletters** — "This Week in Rust", "Python Weekly", etc.
4. **Open source the project** — Dogfood: use Necromancer to find tools for building Necromancer
5. **Search as "power user" feature** — Feed brings traffic; search retains power users

---

## File Structure (Proposed)

```
necromancer/
├── pyproject.toml
├── README.md
├── .env.example
├── alembic/                 # DB migrations
├── src/
│   ├── necromancer/
│   │   ├── __init__.py
│   │   ├── config.py        # Settings, API keys
│   │   ├── db/
│   │   │   ├── __init__.py
│   │   │   ├── models.py    # SQLAlchemy models
│   │   │   └── session.py
│   │   ├── github/
│   │   │   ├── __init__.py
│   │   │   ├── client.py
│   │   │   └── fetcher.py
│   │   ├── embeddings/
│   │   │   ├── __init__.py
│   │   │   ├── provider.py
│   │   │   └── pipeline.py
│   │   ├── clustering/
│   │   │   ├── __init__.py
│   │   │   ├── engine.py
│   │   │   └── namer.py
│   │   ├── agents/
│   │   │   ├── __init__.py
│   │   │   ├── interpreter.py
│   │   │   ├── scout.py
│   │   │   ├── archivist.py
│   │   │   └── curator.py
│   │   ├── search/
│   │   │   ├── __init__.py
│   │   │   └── orchestrator.py
│   │   ├── resurfacing/
│   │   │   ├── __init__.py
│   │   │   ├── scheduler.py
│   │   │   ├── picker.py
│   │   │   └── feed_generator.py
│   │   ├── api/
│   │   │   ├── __init__.py
│   │   │   ├── main.py
│   │   │   └── routes/
│   │   │       ├── search.py
│   │   │       └── feed.py
│   │   └── utils/
│   │       ├── __init__.py
│   │       ├── deps.py      # Dependency parsing
│   │       └── readme.py    # README fetching/cleaning
│   └── scripts/
│       ├── fetch_repos.py
│       ├── embed_corpus.py
│       ├── cluster_domains.py
│       ├── analyze_corpus.py
│       └── generate_feed.py
├── tests/
│   ├── test_archivist.py
│   ├── test_search.py
│   └── fixtures/
└── frontend/                # HTMX + Tailwind (optional)
    ├── index.html
    └── feed.html
```

---

## Key Configuration (.env)

```env
# GitHub
GITHUB_TOKENS=ghp_xxx,ghp_yyy  # Comma-separated for rotation

# LLMs
GEMINI_API_KEY=xxx             # Google AI Studio
GROQ_API_KEY=xxx               # Groq
NVIDIA_API_KEY=xxx             # NVIDIA NIM (DeepSeek V4, Qwen3)

# Vector DB
CHROMA_PATH=./data/chroma

# Database
DATABASE_URL=sqlite:///./data/necromancer.db

# Clustering
HDBSCAN_MIN_CLUSTER_SIZE=15
HDBSCAN_MIN_SAMPLES=5

# Resurfacing
RECYCLE_AFTER_DAYS=180
FEED_PER_DOMAIN_LIMIT=50       # Soft limit before pagination

# App
ENV=development
LOG_LEVEL=INFO
```

---

## Success Metrics (Post-Launch)

| Metric | Target (3 months) |
|--------|-------------------|
| Daily feed unique visitors | 500+ |
| Search queries/day | 100+ |
| Repos in corpus | 50,000+ |
| Domains discovered | 30+ |
| Archivist accuracy (eval set) | >90% |
| User "this helped" rate | >15% |

---

## Next Immediate Actions

1. **Create project structure** with `pyproject.toml` and core config
2. **Set up GitHub client** with token rotation and rate limiting
3. **Fetch first 5,000 repos** across 5 languages
4. **Test embedding pipeline** with Qwen3 via NVIDIA NIM
5. **Build Archivist prototype** and create 20-repo eval set

---

*This plan is a living document. Update as decisions are made and risks materialize.*