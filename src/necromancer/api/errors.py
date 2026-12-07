"""One error shape for every failure: {"error": {"code", "message"}}."""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse

from necromancer.contrib.rules import RuleError, next_day

NO_STORE = {"Cache-Control": "no-store"}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}


def error_body(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


def error_response(status: int, code: str, message: str, headers: dict | None = None) -> JSONResponse:
    return JSONResponse(error_body(code, message), status_code=status, headers={**NO_STORE, **(headers or {})})


#: Which HTTP status each rule refusal maps to.
RULE_STATUS = {
    "banned": 403,
    "terms": 403,
    "terms_version": 409,
    "account_age": 403,
    "not_maintainer": 403,
    "own_contribution": 403,
    "self": 400,
    "daily_limit": 429,
    "not_reviewable": 409,
    "not_open": 409,
    "not_conflict": 409,
    "no_user": 404,
    "not_found": 404,
}

_STATUS_CODES = {
    400: "bad_request", 401: "not_signed_in", 403: "forbidden", 404: "not_found", 405: "method_not_allowed",
    409: "conflict", 413: "too_large", 415: "unsupported_media_type", 429: "rate_limited",
    500: "internal", 502: "upstream", 503: "unavailable",
}


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError):
        return error_response(exc.status, exc.code, exc.message, exc.headers)

    @app.exception_handler(RuleError)
    async def _rule_error(request: Request, exc: RuleError):
        status = RULE_STATUS.get(exc.code, 400)
        headers = None
        if status == 429:  # a daily allowance: it comes back at midnight UTC
            now = request.app.state.ctx.clock()
            wait = (next_day(now) - now).total_seconds()
            headers = {"Retry-After": str(max(1, int(wait)))}
        return error_response(status, exc.code, exc.message, headers)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        code = _STATUS_CODES.get(exc.status_code, "error")
        message = exc.detail if isinstance(exc.detail, str) else code.replace("_", " ")
        if exc.status_code == 404 and message == "Not Found":
            message = "Nothing here."
        return error_response(exc.status_code, code, message, getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        parts = []
        for err in exc.errors()[:5]:
            where = ".".join(str(p) for p in err.get("loc", ()) if p not in ("body", "query", "path"))
            parts.append(f"{where}: {err.get('msg', 'invalid')}" if where else str(err.get("msg", "invalid")))
        return error_response(422, "invalid_request", "; ".join(parts) or "The request is not valid.")
