"""Dynamic domain clustering via HDBSCAN (Section 7)."""
import json
from typing import Optional
import numpy as np
from hdbscan import HDBSCAN
from loguru import logger

from necromancer.config import settings
from necromancer.db.session import get_session
from necromancer.db.models import Repo, Domain


def build_domains(repos_with_embeddings: list[tuple[int, list[float]]]) -> dict[int, list[int]]:
    """Cluster repos by embedding similarity. Returns {cluster_id: [repo_ids]}."""
    if not repos_with_embeddings:
        return {}

    repo_ids = [r[0] for r in repos_with_embeddings]
    embeddings = np.array([r[1] for r in repos_with_embeddings])

    clusterer = HDBSCAN(
        min_cluster_size=settings.hdbscan_min_cluster_size,
        min_samples=settings.hdbscan_min_samples,
        metric=settings.hdbscan_metric,
    )
    labels = clusterer.fit_predict(embeddings)

    clusters = {}
    noise_count = 0
    for repo_id, label in zip(repo_ids, labels):
        if label == -1:
            noise_count += 1
            continue
        clusters.setdefault(int(label), []).append(repo_id)

    logger.info(f"Clustered {len(repo_ids)} repos into {len(clusters)} domains ({noise_count} noise)")
    return clusters


def store_domains(clusters: dict[int, list[int]], domain_names: dict[int, str]) -> list[Domain]:
    """Store cluster results in the Domain table and assign repos."""
    domains = []
    domain_map = {}
    with get_session() as session:
        session.query(Domain).delete()
        for cluster_id, repo_ids in clusters.items():
            domain = Domain(
                cluster_id=cluster_id,
                name=domain_names.get(cluster_id, f"Domain {cluster_id}"),
                description="",
                repo_count=len(repo_ids),
            )
            session.add(domain)
            session.flush()
            domains.append(domain)
            domain_map[cluster_id] = domain.id

        for cluster_id, repo_ids in clusters.items():
            domain_id = domain_map[cluster_id]
            session.query(Repo).filter(Repo.github_id.in_(repo_ids)).update(
                {Repo.domain_id: domain_id}, synchronize_session=False
            )
    return domains


def get_cluster_repo_mapping() -> dict[int, list[int]]:
    """Read cluster assignments from the Domain table."""
    mapping = {}
    with get_session() as session:
        for domain in session.query(Domain).all():
            mapping[domain.cluster_id] = []
    return mapping
