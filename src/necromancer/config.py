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

    # Embedding — PERMANENT: local sentence-transformers
    # Rationale: NVIDIA NIM embedding endpoint returns 404 (broken server-side).
    # Local all-MiniLM-L6-v2 is zero-cost, zero-rate-limit, and 384-dim is
    # sufficient for repo-level semantic search. If NIM is fixed later, add a
    # "nim" option here and update EmbeddingPipeline to use it.
    embedding_provider: str = "local"  # "local" or "nim" (nim is broken)
    embedding_model: str = "all-MiniLM-L6-v2"
    embedding_batch_size: int = 32
    embedding_dim: int = 384

    # Archivist
    archivist_model: str = "nvidia/nemotron-3-super-120b-a12b"
    archivist_provider: str = "nim"  # Nemotron 3 Super primary (Kimi K3 429s on every request)

    # App
    env: str = "development"
    log_level: str = "INFO"

    @property
    def github_token_list(self) -> list[str]:
        return [t.strip() for t in self.github_tokens.split(",") if t.strip()]


settings = Settings()