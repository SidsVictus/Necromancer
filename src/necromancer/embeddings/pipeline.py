import os
import asyncio
from typing import List, Optional
import httpx
import numpy as np
import chromadb
from chromadb.config import Settings as ChromaSettings
from loguru import logger

from necromancer.config import settings
from necromancer.db.session import get_session
from necromancer.db.models import Repo

try:
    from sentence_transformers import SentenceTransformer
except ImportError:
    SentenceTransformer = None


class EmbeddingProvider:
    def __init__(self):
        self.api_key = settings.nvidia_api_key
        self.base_url = "https://integrate.api.nvidia.com/v1"
        self.model = settings.embedding_model
        self.dim = settings.embedding_dim
        self.client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=60.0,
            headers={"Authorization": f"Bearer {self.api_key}"},
        )

    async def embed(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        resp = await self.client.post(
            "/embeddings",
            json={"model": self.model, "input": texts, "encoding_format": "float"},
        )
        resp.raise_for_status()
        data = resp.json()
        return [item["embedding"] for item in data["data"]]

    async def close(self):
        await self.client.aclose()


class LocalEmbeddingProvider:
    """Fallback using sentence-transformers locally if needed."""
    def __init__(self):
        if SentenceTransformer is None:
            raise ImportError("sentence-transformers not installed. Run: pip install sentence-transformers")
        self.model = SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2")
        self.dim = 384

    def embed(self, texts: List[str]) -> List[List[float]]:
        return self.model.encode(texts, convert_to_numpy=True).tolist()


class EmbeddingPipeline:
    def __init__(self, provider=None):
        if provider is not None:
            self.provider = provider
        elif settings.embedding_provider == "nim":
            raise RuntimeError(
                "NVIDIA NIM embedding is broken (404). "
                "Set EMBEDDING_PROVIDER=local in .env or use the default."
            )
        else:
            self.provider = LocalEmbeddingProvider()
        self.chroma = chromadb.PersistentClient(
            path=str(settings.chroma_path),
            settings=ChromaSettings(anonymized_telemetry=False),
        )
        self.collection = self.chroma.get_or_create_collection(
            name=settings.chroma_collection,
            metadata={"hnsw:space": "cosine"},
        )

    def _embed_sync(self, texts: List[str]) -> List[List[float]]:
        """Embed texts, handling both sync and async providers."""
        import asyncio
        if hasattr(self.provider, 'embed'):
            result = self.provider.embed(texts)
            if asyncio.iscoroutine(result):
                return asyncio.run(result)
            return result
        raise ValueError("Provider has no embed method")

    def process_batch(self, repos: List[Repo]) -> int:
        texts = []
        ids = []
        metadatas = []

        for repo in repos:
            text_parts = []
            if repo.description:
                text_parts.append(repo.description)
            if repo.readme:
                text_parts.append(repo.readme[:3000])
            if repo.topics:
                import json
                topics = json.loads(repo.topics)
                text_parts.append(" ".join(topics))
            text = " ".join(text_parts)
            if text.strip():
                texts.append(text)
                ids.append(str(repo.github_id))
                status_val = repo.status.value if hasattr(repo.status, 'value') else repo.status
                metadatas.append({
                    "full_name": repo.full_name,
                    "language": repo.language or "",
                    "stars": repo.stars,
                    "status": status_val,
                })

        if not texts:
            return 0

        embeddings = self._embed_sync(texts)

        self.collection.upsert(
            ids=ids,
            embeddings=embeddings,
            metadatas=metadatas,
            documents=texts,
        )

        with get_session() as session:
            for repo, emb_id in zip(repos, ids):
                repo.embedding_id = emb_id
                session.add(repo)

        return len(texts)

    def run_full_corpus(self, batch_size: int = 32):
        with get_session() as session:
            repos = session.query(Repo).filter(Repo.embedding_id.is_(None)).all()
            logger.info(f"Embedding {len(repos)} repos...")

            # Copy needed data before session closes
            repo_data = []
            for repo in repos:
                repo_data.append({
                    'github_id': repo.github_id,
                    'full_name': repo.full_name,
                    'description': repo.description,
                    'readme': repo.readme,
                    'topics': repo.topics,
                    'language': repo.language,
                    'stars': repo.stars,
                    'status': repo.status,
                })

        for i in range(0, len(repo_data), batch_size):
            batch_dicts = repo_data[i:i + batch_size]
            count = self._process_batch_dicts(batch_dicts)
            logger.info(f"Batch {i//batch_size + 1}: {count} embedded")

    def _process_batch_dicts(self, repo_dicts: list[dict]) -> int:
        """Process a batch of repo dicts (detached from session)."""
        texts = []
        ids = []
        metadatas = []

        for rd in repo_dicts:
            text_parts = []
            if rd.get("description"):
                text_parts.append(rd["description"])
            if rd.get("readme"):
                text_parts.append(rd["readme"][:3000])
            if rd.get("topics"):
                import json
                topics = json.loads(rd["topics"])
                text_parts.append(" ".join(topics))
            text = " ".join(text_parts)
            if text.strip():
                texts.append(text)
                ids.append(str(rd["github_id"]))
                status_val = rd["status"].value if hasattr(rd["status"], 'value') else rd["status"]
                metadatas.append({
                    "full_name": rd["full_name"],
                    "language": rd.get("language") or "",
                    "stars": rd.get("stars", 0),
                    "status": status_val,
                })

        if not texts:
            return 0

        embeddings = self._embed_sync(texts)

        self.collection.upsert(
            ids=ids,
            embeddings=embeddings,
            metadatas=metadatas,
            documents=texts,
        )

        # Update embedding_id in DB
        with get_session() as session:
            for rd, emb_id in zip(repo_dicts, ids):
                db_repo = session.query(Repo).filter(Repo.github_id == rd["github_id"]).first()
                if db_repo:
                    db_repo.embedding_id = emb_id

        return len(texts)

    def search(self, query: str, top_k: int = 100, filter_dict: dict = None) -> List[dict]:
        query_emb = self._embed_sync([query])[0]
        results = self.collection.query(
            query_embeddings=[query_emb],
            n_results=top_k,
            where=filter_dict,
            include=["metadatas", "documents", "distances"],
        )
        return [
            {
                "id": id_,
                "metadata": meta,
                "document": doc,
                "distance": dist,
            }
            for id_, meta, doc, dist in zip(
                results["ids"][0],
                results["metadatas"][0],
                results["documents"][0],
                results["distances"][0],
            )
        ]