"""Recompute craft scores in the database."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from necromancer.db.models import Repo
from necromancer.ranking.craft import score_repo


def rescore(session: Session, limit: int | None = None, batch: int = 500) -> dict:
    """Score every repo (or the first ``limit`` by id). Returns simple counts."""
    ids = session.scalars(select(Repo.id).order_by(Repo.id).limit(limit)).all()
    done = scored = 0
    for start in range(0, len(ids), batch):
        chunk = session.scalars(select(Repo).where(Repo.id.in_(ids[start:start + batch]))).all()
        for repo in chunk:
            score, parts = score_repo(repo)
            repo.quality_score = score
            repo.quality_parts = parts
            done += 1
            scored += score is not None
        session.commit()
    return {"repos": done, "scored": scored}
