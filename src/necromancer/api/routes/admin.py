"""Maintainers: settle disputes and conflicts, ban accounts.

A maintainer is a user with ``is_maintainer`` set: logins listed in the
``NECRO_MAINTAINERS`` environment variable get it when they sign in.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, Field

from necromancer.api import auth
from necromancer.api.context import ctx_of
from necromancer.api.responses import json_response
from necromancer.api.routes.contrib import _as_user
from necromancer.contrib import service

router = APIRouter(prefix="/api/admin", tags=["maintainers"], dependencies=[Depends(auth.contributions_on)])
WRITE = [Depends(auth.csrf_protect)]


class LabelIn(BaseModel):
    label: str = Field(..., min_length=1, max_length=20)


class BanIn(BaseModel):
    banned: bool = True


@router.get("/disputes", summary="Labels the second look disagreed with")
def disputes(request: Request):
    ctx = ctx_of(request)
    return json_response({"disputes": _as_user(ctx, request, lambda s, u: service.list_disputes(s, u))})


@router.post("/disputes/{contribution_id}", summary="Settle a dispute with your own label", dependencies=WRITE)
def settle_dispute(request: Request, body: LabelIn, contribution_id: int = Path(..., ge=1, le=2**63 - 1)):
    ctx = ctx_of(request)
    return json_response(_as_user(
        ctx, request, lambda s, u: service.settle_dispute(s, u, contribution_id, body.label, ctx.clock())))


@router.get("/conflicts", summary="Confirmed labels that disagree with an earlier verdict")
def conflicts(request: Request):
    ctx = ctx_of(request)
    return json_response({"conflicts": _as_user(ctx, request, lambda s, u: service.list_conflicts(s, u))})


@router.post("/conflicts/{contribution_id}", summary="Pick the project's status", dependencies=WRITE)
def settle_conflict(request: Request, body: LabelIn, contribution_id: int = Path(..., ge=1, le=2**63 - 1)):
    ctx = ctx_of(request)
    return json_response(_as_user(
        ctx, request, lambda s, u: service.settle_conflict(s, u, contribution_id, body.label, ctx.clock())))


@router.post("/users/{login}/ban", summary="Ban or unban an account", dependencies=WRITE)
def ban(request: Request, login: str, body: BanIn | None = None):
    ctx = ctx_of(request)
    banned = True if body is None else body.banned
    return json_response(_as_user(ctx, request, lambda s, u: service.set_ban(s, u, login, banned, ctx.clock())))
