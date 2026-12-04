"""JSON responses with cache headers and ETags."""
from __future__ import annotations

import hashlib

import orjson
from fastapi import Request
from starlette.responses import Response


def _dumps(data) -> bytes:
    return orjson.dumps(data, option=orjson.OPT_NON_STR_KEYS)


def json_response(data, status: int = 200, headers: dict | None = None) -> Response:
    return Response(_dumps(data), status_code=status, media_type="application/json",
                    headers={"Cache-Control": "no-store", **(headers or {})})


def cached_json(request: Request, data, max_age: int = 60) -> Response:
    """Public, cacheable JSON. Answers 304 when the client already has this body."""
    body = _dumps(data)
    etag = 'W/"' + hashlib.blake2b(body, digest_size=12).hexdigest() + '"'
    headers = {"ETag": etag, "Cache-Control": f"public, max-age={max_age}", "Vary": "Accept-Encoding, Origin"}
    match = request.headers.get("if-none-match", "")
    if match and (match.strip() == "*" or etag in [m.strip() for m in match.split(",")]):
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)
