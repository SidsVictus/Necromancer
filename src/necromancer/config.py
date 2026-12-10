from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # GitHub
    github_tokens: str = Field(default="", description="Comma-separated GitHub PATs")
    github_api_base: str = "https://api.github.com"
    github_per_hour_limit: int = 5000

    # LLMs
    gemini_api_key: str = Field(default="", description="Google AI Studio API key")
    groq_api_key: str = Field(default="", description="Groq API key")
    nvidia_api_key: str = Field(default="", description="NVIDIA NIM API key")
    cerebras_api_key: str = Field(default="", description="Cerebras API key")
    openrouter_api_key: str = Field(default="", description="OpenRouter API key")

    # Vector DB
    chroma_path: Path = Path("./data/chroma")
    chroma_collection: str = "repo_embeddings"

    # Database
    database_url: str = "sqlite:///./data/necromancer.db"

    # Clustering
    hdbscan_min_cluster_size: int = 8
    hdbscan_min_samples: int = 3
    hdbscan_metric: str = "euclidean"

    # Resurfacing
    recycle_after_days: int = 180
    feed_per_domain_limit: int = 50

    # Embedding. PERMANENT: local sentence-transformers
    # Rationale: NVIDIA NIM embedding endpoint returns 404 (broken server-side).
    # Local all-MiniLM-L6-v2 is zero-cost, zero-rate-limit, and 384-dim is
    # sufficient for repo-level semantic search. If NIM is fixed later, add a
    # "nim" option here and update EmbeddingPipeline to use it.
    embedding_provider: str = "local"  # "local" or "nim" (nim is broken)
    embedding_model: str = "all-MiniLM-L6-v2"
    embedding_batch_size: int = 32
    embedding_dim: int = 384

    # Archivist. No model is chosen yet, so nothing is preset: name the
    # providers to try, in order, and give each one a model, for example
    #   ARCHIVIST_PROVIDERS=nim,groq
    #   ARCHIVIST_NIM_MODEL=...   ARCHIVIST_GROQ_MODEL=...
    # (every ARCHIVIST_* option is listed in src/necromancer/agents/providers.py)
    archivist_providers: str = ""
    archivist_provider: str = ""   # older single-provider name, still honoured
    archivist_model: str = ""

    # Sampling: every (language, star bucket, last-push stratum) cell is drawn
    # separately, so quiet old projects get in as well as busy ones.
    sample_star_buckets: str = "10..50,50..200,200..1000,1000..5000"
    # name:newest_days:oldest_days (blank oldest = no limit)
    sample_push_strata: str = "fresh:0:90,recent:90:365,quiet:365:1095,dormant:1095:"

    # Daily picks
    feed_picks_per_day: int = 6          # one lead and five more
    feed_shelf_size: int = 6             # projects shown per domain shelf
    feed_schedule_days: int = 14         # how many days ahead the static site is given

    # Static site export
    frontend_dir: Path = Path("./FRONTEND")
    site_url: str = "https://necromancer.surge.sh/"
    # Verdicts the site may not show, by the start of `classified_by`, comma separated. NVIDIA's hosted
    # endpoints ("nim:") are a trial for testing only: their answers may not be used in production or
    # handed on, so a repo they judged is exported as not judged yet. "legacy" verdicts (before 5 Dec) came
    # from hosted providers, NVIDIA's among them, with no record of which, so they are hidden too; local
    # Bolt re-judged them on 8 Dec. Blank = show every verdict.
    public_hidden_judges: str = "nim:,legacy"

    # API server
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    api_cors_origins: str = ""           # comma-separated; blank = same origin only
    api_rate_limit_per_minute: int = 90  # per visitor, all endpoints
    api_search_limit_per_minute: int = 30
    public_base_url: str = "http://127.0.0.1:8000"

    # Sign-in (GitHub OAuth app) and sessions. Blank = contributions are off.
    github_oauth_client_id: str = ""
    github_oauth_client_secret: str = ""
    session_secret: str = ""
    account_link_secret: str = ""        # recognises a deleted account that returns; blank = session_secret
    session_days: int = 30
    dev_login: bool = False              # local testing only: sign in without GitHub

    # Contributions
    contrib_max_stars: int = 5000
    contrib_daily_limit: int = 30
    contrib_new_account_daily_limit: int = 10
    contrib_new_account_days: int = 30   # a GitHub account younger than this counts as new
    contrib_min_account_age_days: int = 7
    contrib_terms_version: str = "2026-12-05"

    # App
    env: str = "development"
    log_level: str = "INFO"

    @property
    def github_token_list(self) -> list[str]:
        return [t.strip() for t in self.github_tokens.split(",") if t.strip()]

    @property
    def star_bucket_list(self) -> list[tuple[int, int]]:
        out = []
        for part in self.sample_star_buckets.split(","):
            lo, _, hi = part.strip().partition("..")
            if lo and hi:
                out.append((int(lo), int(hi)))
        return out

    @property
    def push_strata_list(self) -> list[tuple[str, int, int | None]]:
        """[(name, newest_days_ago, oldest_days_ago or None)]"""
        out = []
        for part in self.sample_push_strata.split(","):
            bits = part.strip().split(":")
            if len(bits) == 3 and bits[0]:
                out.append((bits[0], int(bits[1] or 0), int(bits[2]) if bits[2] else None))
        return out

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.api_cors_origins.split(",") if o.strip()]

    @property
    def contributions_enabled(self) -> bool:
        # dev_login only counts on a development machine, never in production.
        dev = self.dev_login and self.env == "development"
        return bool(self.session_secret) and (
            dev or bool(self.github_oauth_client_id and self.github_oauth_client_secret)
        )


settings = Settings()