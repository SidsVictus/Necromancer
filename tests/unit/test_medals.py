"""The medal ladder and awards."""
from datetime import datetime

import pytest
from sqlalchemy import select

from necromancer.contrib import medals
from necromancer.db.models import MedalAward, User

NOW = datetime(2026, 12, 5)


def test_ladder_matches_the_page():
    assert [(m.name, m.at) for m in medals.LADDER] == [
        ("First Shovel", 1), ("Gravedigger", 10), ("Groundskeeper", 50),
        ("Undertaker", 100), ("Bone Collector", 500), ("Necromancer", 1000),
    ]


@pytest.mark.parametrize("count,earned,nxt", [
    (0, [], "first-shovel"), (1, ["first-shovel"], "gravedigger"), (9, ["first-shovel"], "gravedigger"),
    (10, ["first-shovel", "gravedigger"], "groundskeeper"), (499, 4, "bone-collector"),
    (500, 5, "necromancer"), (999, 5, "necromancer"), (1000, 6, None), (5000, 6, None),
])
def test_thresholds(count, earned, nxt):
    got = [m.id for m in medals.earned(count)]
    assert (got if isinstance(earned, list) else len(got)) == earned
    n = medals.next_medal(count)
    assert (n.id if n else None) == nxt


def test_progress():
    assert medals.progress(0) == {"count": 0, "from": 0, "to": 1, "fraction": 0.0, "remaining": 1}
    p = medals.progress(30)
    assert p["from"] == 10 and p["to"] == 50 and p["fraction"] == 0.5 and p["remaining"] == 20
    assert medals.progress(1200)["to"] is None and medals.progress(1200)["fraction"] == 1.0


def test_award_writes_each_medal_once(tmp_db):
    user = User(github_id=1, login="a")
    tmp_db.add(user)
    tmp_db.flush()
    assert [m.id for m in medals.award(tmp_db, user.id, 10, NOW)] == ["first-shovel", "gravedigger"]
    assert medals.award(tmp_db, user.id, 10, NOW) == []
    assert [m.id for m in medals.award(tmp_db, user.id, 50, NOW)] == ["groundskeeper"]
    tmp_db.commit()
    assert len(tmp_db.scalars(select(MedalAward)).all()) == 3
