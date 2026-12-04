"""The medal ladder. Counted on confirmed labels (see rules.py for why)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from necromancer.db.models import MedalAward


@dataclass(frozen=True)
class Medal:
    id: str
    name: str
    at: int
    caption: str | None = None

    def as_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "at": self.at, "caption": self.caption}


LADDER: tuple[Medal, ...] = (
    Medal("first-shovel", "First Shovel", 1),
    Medal("gravedigger", "Gravedigger", 10),
    Medal("groundskeeper", "Groundskeeper", 50),
    Medal("undertaker", "Undertaker", 100),
    Medal("bone-collector", "Bone Collector", 500),
    Medal("necromancer", "Necromancer", 1000, "at this point it is your site too"),
)
BY_ID = {m.id: m for m in LADDER}

COUNTS_WHAT = "confirmed labels: ones a second person agreed with"


def earned(count: int) -> list[Medal]:
    return [m for m in LADDER if count >= m.at]


def next_medal(count: int) -> Medal | None:
    return next((m for m in LADDER if count < m.at), None)


def progress(count: int) -> dict:
    """How far along the way to the next medal, 0..1."""
    nxt = next_medal(count)
    prev = max((m.at for m in LADDER if m.at <= count), default=0)
    if nxt is None:
        return {"count": count, "from": prev, "to": None, "fraction": 1.0, "remaining": 0}
    span = nxt.at - prev
    return {
        "count": count,
        "from": prev,
        "to": nxt.at,
        "fraction": round((count - prev) / span, 4) if span else 0.0,
        "remaining": nxt.at - count,
    }


def award(session: Session, user_id: int, count: int, now: datetime) -> list[Medal]:
    """Write any medal earned at ``count`` that is not on record yet. Returns the new ones."""
    have = set(session.scalars(select(MedalAward.medal).where(MedalAward.user_id == user_id)))
    fresh = [m for m in earned(count) if m.id not in have]
    for m in fresh:
        session.add(MedalAward(user_id=user_id, medal=m.id, awarded_at=now))
    if fresh:
        session.flush()
    return fresh
