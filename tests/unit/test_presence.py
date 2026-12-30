"""The "still there?" check: only a confirmed 404 by id takes a repo off the site."""
import asyncio
from datetime import datetime

import httpx
from sqlalchemy import select

from necromancer.db.models import Repo, RepoStatus
from necromancer.export.shape import eligible_filter
from necromancer.github.presence import check
from necromancer.github.store import apply_fetched


class FakeGql:
    def __init__(self, answers=None, fail=False):
        self.answers = answers or {}   # full_name -> databaseId (missing = not found)
        self.fail = fail
        self.queries = 0

    async def query(self, q):
        self.queries += 1
        if self.fail:
            raise RuntimeError("network")
        data = {}
        for line in q.splitlines():
            line = line.strip()
            if not line.startswith("r") or line.startswith("rateLimit"):
                continue
            alias = line.split(":")[0]
            owner = line.split('owner: "')[1].split('"')[0]
            name = line.split('name: "')[1].split('"')[0]
            got = self.answers.get(f"{owner}/{name}")
            data[alias] = {"databaseId": got} if got is not None else None
        return {"data": data}


class FakeRest:
    def __init__(self, codes):
        self.codes = codes  # github_id -> status code

    async def request(self, method, path):
        gid = int(path.rsplit("/", 1)[1])
        code = self.codes.get(gid, 200)
        if code == "boom":
            raise httpx.ConnectError("down")
        if code >= 400:
            req = httpx.Request(method, "https://api.github.com" + path)
            raise httpx.HTTPStatusError("x", request=req, response=httpx.Response(code, request=req))
        return httpx.Response(200)


ROWS = [(1, "a/kept", 11), (2, "a/deleted", 12), (3, "a/renamed", 13), (4, "a/flaky", 14), (5, "a/reused", 15)]


def test_only_confirmed_404_counts_as_gone():
    gql = FakeGql({"a/kept": 11, "a/reused": 999})          # a/reused now names a different repo
    rest = FakeRest({12: 404, 13: 200, 14: "boom", 15: 404})
    out = asyncio.run(check(gql, rest, ROWS))
    assert sorted(out.there) == [1, 3]
    assert sorted(out.gone) == [2, 5]
    assert out.unsure == [4]
    assert out.moved == ["a/renamed"]


def test_failed_batch_marks_nothing_gone():
    out = asyncio.run(check(FakeGql(fail=True), FakeRest({}), ROWS))
    assert out.gone == [] and sorted(out.unsure) == [1, 2, 3, 4, 5]


def test_batches_of_100():
    rows = [(i, f"o/r{i}", i) for i in range(1, 251)]
    gql = FakeGql({f"o/r{i}": i for i in range(1, 251)})
    out = asyncio.run(check(gql, FakeRest({}), rows))
    assert gql.queries == 3 and len(out.there) == 250


def _repo(session, gid, **kw):
    r = Repo(github_id=gid, full_name=f"o/r{gid}", status=RepoStatus.MAINTAINED.value, archived=False, **kw)
    session.add(r)
    session.commit()
    return r


def test_gone_repo_is_not_eligible(tmp_db):
    _repo(tmp_db, 1)
    _repo(tmp_db, 2, gone_at=datetime(2026, 12, 29))
    shown = tmp_db.scalars(select(Repo.github_id).where(*eligible_filter())).all()
    assert shown == [1]


def test_fetch_that_finds_it_clears_gone(tmp_db):
    r = _repo(tmp_db, 3, gone_at=datetime(2026, 12, 29))
    apply_fetched(r, {"github_id": 3, "full_name": "o/r3"})
    assert r.gone_at is None
