"""Is the repo still on GitHub? Find repos that were deleted or made private after we fetched them.

One GraphQL query asks about up to 100 repos by name (one point each query). A repo the query does not
find under its stored name, or finds as a different repo, is asked about once more by its permanent id
over REST: that still finds a repo that was renamed or moved to another owner. Only a 404 (or 451,
blocked) there counts as gone. Any other failure leaves the row as it was, so a bad network hour can
never take repos off the site.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

import httpx
from loguru import logger

GONE_CODES = (404, 451)


@dataclass
class Presence:
    there: list[int] = field(default_factory=list)      # repo row ids GitHub still has
    gone: list[int] = field(default_factory=list)       # row ids confirmed deleted or private
    unsure: list[int] = field(default_factory=list)     # could not tell this time
    moved: list[str] = field(default_factory=list)      # stored names that now redirect elsewhere


def _query(rows: list[tuple[int, str, int]]) -> str:
    parts = []
    for i, (_, full_name, _) in enumerate(rows):
        owner, _, name = full_name.partition("/")
        parts.append(f"  r{i}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{ databaseId }}")
    return "query {\n" + "\n".join(parts) + "\n  rateLimit { cost remaining limit resetAt }\n}\n"


async def by_id(rest, github_id: int) -> bool | None:
    """True if GitHub has a repo with this id, False if it answers 404/451, None if it could not say."""
    try:
        await rest.request("GET", f"/repositories/{github_id}")
        return True
    except httpx.HTTPStatusError as exc:
        return False if exc.response.status_code in GONE_CODES else None
    except Exception as exc:  # network trouble, rate limit: decide another time
        logger.debug(f"presence: id {github_id}: {type(exc).__name__}")
        return None


async def check(gql, rest, rows: list[tuple[int, str, int]], batch: int = 100) -> Presence:
    """rows: [(repo row id, full_name, github_id)]."""
    out = Presence()
    for start in range(0, len(rows), batch):
        chunk = rows[start:start + batch]
        try:
            data = (await gql.query(_query(chunk))).get("data") or {}
        except Exception as exc:
            logger.warning(f"presence: a batch of {len(chunk)} failed ({type(exc).__name__}); skipped")
            out.unsure.extend(r[0] for r in chunk)
            continue
        for i, (row_id, full_name, github_id) in enumerate(chunk):
            node = data.get(f"r{i}")
            if node and node.get("databaseId") == github_id:
                out.there.append(row_id)
                continue
            found = await by_id(rest, github_id)
            if found is True:
                out.there.append(row_id)
                out.moved.append(full_name)
            elif found is False:
                out.gone.append(row_id)
            else:
                out.unsure.append(row_id)
    return out
