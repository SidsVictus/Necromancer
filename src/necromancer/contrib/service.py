"""Contributions, second looks, disputes and accounts, on the database.

Everything here takes an open session and a clock value and never commits:
the caller owns the transaction. The rules themselves live in rules.py.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import random
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import false, func, or_, select, update
from sqlalchemy.orm import Session

from necromancer.contrib import medals as medal_ladder
from necromancer.contrib import rules
from necromancer.contrib.rules import RuleError
from necromancer.db.models import (
    Contribution,
    ContributionState,
    MedalAward,
    Repo,
    RepoStatus,
    Review,
    User,
)

README_START = 2000


@dataclass(frozen=True)
class ContribConfig:
    max_stars: int = 5000
    daily_limit: int = 30
    new_account_daily_limit: int = 10
    new_account_days: int = 30
    min_account_age_days: int = 7
    terms_version: str = "1"

    @classmethod
    def from_settings(cls, s) -> ContribConfig:
        return cls(
            max_stars=s.contrib_max_stars,
            daily_limit=s.contrib_daily_limit,
            new_account_daily_limit=s.contrib_new_account_daily_limit,
            new_account_days=s.contrib_new_account_days,
            min_account_age_days=s.contrib_min_account_age_days,
            terms_version=s.contrib_terms_version,
        )


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def iso(dt: datetime | None) -> str | None:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def day(dt: datetime | None) -> str | None:
    return dt.strftime("%Y-%m-%d") if dt else None


def parse_github_time(value) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(str(value)[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def _status(value) -> str:
    return str(getattr(value, "value", value) or RepoStatus.UNKNOWN.value)


def facts_from_meta(meta: dict) -> dict:
    """The public facts about a repository, from a GitHub REST object."""
    full = meta.get("full_name") or ""
    owner, _, name = full.partition("/")
    lic = meta.get("license") or {}
    spdx = lic.get("spdx_id") if isinstance(lic, dict) else None
    readme = meta.get("_readme") or ""
    return {
        "full_name": full,
        "owner": owner,
        "name": name,
        "url": f"https://github.com/{full}",
        "description": meta.get("description") or "",
        "language": meta.get("language"),
        "stars": int(meta.get("stargazers_count") or 0),
        "license": spdx if spdx and spdx != "NOASSERTION" else None,
        "topics": list(meta.get("topics") or [])[:8],
        "created": (meta.get("created_at") or "")[:10] or None,
        "last_push": (meta.get("pushed_at") or "")[:10] or None,
        "archived": bool(meta.get("archived")),
        "fork": bool(meta.get("fork")),
        "size_kb": int(meta.get("size") or 0),
        "readme_start": readme[:README_START],
    }


def facts_from_repo(repo: Repo) -> dict:
    owner, _, name = repo.full_name.partition("/")
    try:
        topics = json.loads(repo.topics) if repo.topics else []
    except ValueError:
        topics = []
    return {
        "full_name": repo.full_name,
        "owner": owner,
        "name": name,
        "url": f"https://github.com/{repo.full_name}",
        "description": repo.description or "",
        "language": repo.language,
        "stars": repo.stars or 0,
        "license": repo.license,
        "topics": list(topics)[:8],
        "created": day(repo.created_at),
        "last_push": day(repo.pushed_at),
        "archived": bool(repo.archived),
        "fork": bool(repo.is_fork),
        "size_kb": repo.size_kb or 0,
        "readme_start": (repo.readme or "")[:README_START],
    }


def repo_from_meta(meta: dict, now: datetime) -> Repo:
    lic = meta.get("license") or {}
    spdx = lic.get("spdx_id") if isinstance(lic, dict) else None
    return Repo(
        github_id=int(meta["id"]),
        full_name=meta["full_name"],
        description=meta.get("description"),
        stars=int(meta.get("stargazers_count") or 0),
        language=meta.get("language"),
        topics=json.dumps(list(meta.get("topics") or [])),
        pushed_at=parse_github_time(meta.get("pushed_at")),
        created_at=parse_github_time(meta.get("created_at")),
        license=spdx if spdx and spdx != "NOASSERTION" else None,
        size_kb=int(meta.get("size") or 0),
        default_branch=meta.get("default_branch"),
        archived=bool(meta.get("archived")),
        is_fork=bool(meta.get("fork")),
        homepage=(meta.get("homepage") or None),
        forks=meta.get("forks_count"),
        readme=meta.get("_readme"),
        source="community",
        status=RepoStatus.UNKNOWN.value,
        fetched_at=now,
        updated_at=now,
    )


def find_pool_repo(session: Session, full_name: str, github_id: int | None = None) -> Repo | None:
    if github_id is not None:
        repo = session.scalar(select(Repo).where(Repo.github_id == github_id))
        if repo is not None:
            return repo
    return session.scalar(
        select(Repo).where(func.lower(Repo.full_name) == full_name.lower()).order_by(Repo.id).limit(1)
    )


def pool_info(session: Session, full_name: str, github_id: int | None, user: User | None) -> dict:
    repo = find_pool_repo(session, full_name, github_id)
    mine = None
    if user is not None:
        mine = session.scalar(
            select(Contribution.label).where(
                Contribution.user_id == user.id,
                or_(func.lower(Contribution.full_name) == full_name.lower(),
                    Contribution.github_id == github_id if github_id is not None else false()),
            )
        )
    status = _status(repo.status) if repo is not None else None
    return {
        "in_pool": repo is not None,
        "status": status if status != RepoStatus.UNKNOWN.value else None,
        "already_marked": mine,
    }


# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------

def tombstone_id(key: str, github_id: int) -> int:
    """What a deleted account's row keeps in place of the GitHub id.

    A keyed one-way hash (HMAC-SHA256 with the server secret, cut to 62 bits)
    of the numeric GitHub id. It lets the same GitHub account be matched to
    its old row if it signs in again, so deleting and returning is not a way
    round the second look, the daily allowance, standing or a ban. Without
    the server secret it says nothing about who the person was.

    Always negative, so no sign-in can match it directly, and always below
    -2**62, so it cannot meet the plain ``-row id`` placeholders older
    deletions left behind. Fits a signed 64-bit column.
    """
    digest = hmac.new(key.encode(), f"necro-deleted-account:{int(github_id)}".encode(), hashlib.sha256).digest()
    return -(2**62 + (int.from_bytes(digest[:8], "big") & (2**62 - 1)))


def upsert_github_user(session: Session, *, github_id: int, login: str, avatar_url: str | None,
                       github_created_at: datetime | None, now: datetime,
                       maintainer_logins: frozenset[str] = frozenset(), tombstone_key: str = "") -> User:
    user = session.scalar(select(User).where(User.github_id == github_id))
    if user is None and tombstone_key and github_id > 0:
        # Someone who deleted their account and came back: give them their old
        # row, with the fresh profile filled in below. Their labels, looks,
        # standing and any ban are still on it.
        user = session.scalar(select(User).where(User.github_id == tombstone_id(tombstone_key, github_id)))
        if user is not None:
            user.github_id = github_id
            # A new start date: sessions issued before it are refused (see
            # api/auth.load_user), so a cookie from before the deletion stays dead.
            user.created_at = now
    if user is None:
        user = User(github_id=github_id, login=login, created_at=now)
        session.add(user)
    user.login = login
    user.avatar_url = avatar_url
    if github_created_at is not None:
        user.github_created_at = github_created_at
    user.last_seen_at = now
    if login.lower() in maintainer_logins:
        user.is_maintainer = True
    session.flush()
    return user


def terms_ok(user: User, cfg: ContribConfig) -> bool:
    return bool(user.terms_version) and user.terms_version == cfg.terms_version


def accept_terms(user: User, version: str, cfg: ContribConfig, now: datetime) -> None:
    if version != cfg.terms_version:
        raise RuleError("terms_version", "Those are not the current house rules. Reload the page and read them again.")
    user.terms_version = version
    user.terms_accepted_at = now


def standing(session: Session, user_id: int) -> rules.Standing:
    rows = dict(
        session.execute(
            select(Contribution.state, func.count())
            .where(Contribution.user_id == user_id,
                   Contribution.state.in_([ContributionState.CONFIRMED.value, ContributionState.REJECTED.value]))
            .group_by(Contribution.state)
        ).all()
    )
    confirmed = rows.get(ContributionState.CONFIRMED.value, 0)
    return rules.Standing(decided=confirmed + rows.get(ContributionState.REJECTED.value, 0), confirmed=confirmed)


def _count_today(session: Session, model, user_id: int, now: datetime) -> int:
    return session.scalar(
        select(func.count()).select_from(model)
        .where(model.user_id == user_id, model.created_at >= rules.day_start(now))
    ) or 0


def _one_at_a_time(session: Session, user: User) -> None:
    """Make this transaction take the write lock before it counts anything.

    Two requests from one person at the same moment would otherwise both read
    "nothing used today" and both write, and the daily limit would not hold.
    A write that changes nothing, made first, queues them: SQLite lets one
    writer in at a time (the second waits here until the first has committed),
    and a server database locks this person's row. Everything counted after
    this line includes what the other request wrote.
    """
    users = User.__table__
    session.execute(update(users).where(users.c.id == user.id).values(is_banned=users.c.is_banned))


def _limit(user: User, st: rules.Standing, cfg: ContribConfig, now: datetime) -> tuple[int, str]:
    return rules.daily_limit(
        github_created_at=user.github_created_at, now=now, standing=st, limit=cfg.daily_limit,
        new_account_limit=cfg.new_account_daily_limit, new_account_days=cfg.new_account_days,
    )


def labels_left_today(session: Session, user: User, cfg: ContribConfig, now: datetime) -> tuple[int, int]:
    """(today's allowance, how many labels are still left of it)."""
    limit, _ = _limit(user, standing(session, user.id), cfg, now)
    return limit, max(0, limit - _count_today(session, Contribution, user.id, now))


def check_can_contribute(user: User, cfg: ContribConfig, now: datetime) -> None:
    rules.check_account(
        github_created_at=user.github_created_at, is_banned=user.is_banned,
        terms_ok=terms_ok(user, cfg), now=now, min_age_days=cfg.min_account_age_days,
    )


def user_summary(session: Session, user: User, cfg: ContribConfig, now: datetime) -> dict:
    by_state = dict(
        session.execute(
            select(Contribution.state, func.count()).where(Contribution.user_id == user.id)
            .group_by(Contribution.state)
        ).all()
    )
    looks = session.scalar(select(func.count()).select_from(Review).where(Review.user_id == user.id)) or 0
    confirmed = by_state.get(ContributionState.CONFIRMED.value, 0)
    medal_ladder.award(session, user.id, confirmed, now)  # catches up if anything was missed
    awards = {
        m: at for m, at in session.execute(
            select(MedalAward.medal, MedalAward.awarded_at).where(MedalAward.user_id == user.id)
        ).all()
    }
    st = standing(session, user.id)
    limit, why = _limit(user, st, cfg, now)
    used = _count_today(session, Contribution, user.id, now)
    looks_used = _count_today(session, Review, user.id, now)
    nxt = medal_ladder.next_medal(confirmed)
    try:
        check_can_contribute(user, cfg, now)
        blocked = None
    except RuleError as exc:
        blocked = {"code": exc.code, "message": exc.message}
    return {
        "user": {
            "login": user.login,
            "avatar_url": user.avatar_url,
            "github_created_at": iso(user.github_created_at),
            "member_since": iso(user.created_at),
            "is_maintainer": bool(user.is_maintainer),
        },
        "terms": {
            "current": cfg.terms_version,
            "accepted": terms_ok(user, cfg),
            "accepted_version": user.terms_version,
        },
        "counts": {
            "raised": sum(v for k, v in by_state.items() if k != ContributionState.WITHDRAWN.value),
            "confirmed": confirmed,
            "pending": by_state.get(ContributionState.PENDING.value, 0),
            "disputed": by_state.get(ContributionState.DISPUTED.value, 0),
            "rejected": by_state.get(ContributionState.REJECTED.value, 0),
            "looks": looks,
        },
        "medals": {
            "counts": medal_ladder.COUNTS_WHAT,
            "earned": [
                {**m.as_dict(), "awarded_at": iso(awards.get(m.id))}
                for m in medal_ladder.LADDER if m.id in awards
            ],
            "next": nxt.as_dict() if nxt else None,
            "progress": medal_ladder.progress(confirmed),
        },
        "allowance": {
            "daily_limit": limit,
            "used_today": used,
            "remaining": max(0, limit - used),
            "looks_used_today": looks_used,
            "looks_remaining": max(0, limit - looks_used),
            "resets_at": iso(rules.next_day(now)),
            "why": why,
        },
        "standing": st.as_dict(),
        "can_contribute": blocked is None,
        "blocked": blocked,
    }


# ---------------------------------------------------------------------------
# Contributing
# ---------------------------------------------------------------------------

def needs_metadata(session: Session, refs: list[str]) -> list[tuple[str, str]]:
    """The (owner, name) pairs in ``refs`` that are not in the pool yet."""
    out, seen = [], set()
    for ref in refs:
        try:
            owner, name = rules.parse_repo_ref(ref)
        except RuleError:
            continue
        key = f"{owner}/{name}".lower()
        if key in seen:
            continue
        seen.add(key)
        if find_pool_repo(session, f"{owner}/{name}") is None:
            out.append((owner, name))
    return out


def submit_batch(session: Session, user: User, items: list[dict], metas: dict, cfg: ContribConfig,
                 now: datetime) -> dict:
    """Store a batch of labels. ``metas`` maps lowercase owner/name to the GitHub
    object for projects not in the pool (or to a RuleError if fetching failed).

    Batch-wide problems raise RuleError; per-project problems land in ``refused``.
    """
    check_can_contribute(user, cfg, now)
    if not items:
        raise RuleError("empty_batch", "The cart is empty. It usually is, at first.")
    if len(items) > rules.MAX_BATCH:
        raise RuleError("batch_too_big", f"At most {rules.MAX_BATCH} projects at a time.")
    _one_at_a_time(session, user)
    st = standing(session, user.id)
    limit, _ = _limit(user, st, cfg, now)
    used = _count_today(session, Contribution, user.id, now)
    accepted, refused, seen_names, seen_ids = [], [], set(), set()

    for item in items:
        ref = str(item.get("repo") or "")
        try:
            owner, name = rules.parse_repo_ref(ref)
            label = rules.check_label(item.get("label"))
            note = rules.clean_note(item.get("note"))
            key = f"{owner}/{name}".lower()
            if key in seen_names:
                raise RuleError("duplicate", "That one is in this batch twice.")
            seen_names.add(key)

            repo = find_pool_repo(session, f"{owner}/{name}")
            meta = metas.get(key)
            if isinstance(meta, RuleError):
                raise meta
            if meta is not None:
                reason = rules.refusal_reason(meta, cfg.max_stars)
                if reason:
                    raise RuleError(*reason)
                gh_id, full_name, stars = int(meta["id"]), meta["full_name"], int(meta.get("stargazers_count") or 0)
                if repo is None:
                    repo = find_pool_repo(session, full_name, gh_id)
            elif repo is not None:
                if repo.is_fork:
                    raise RuleError("fork", "That is a fork. Mark the original instead.")
                if (repo.stars or 0) > cfg.max_stars:
                    raise RuleError("too_famous", f"{repo.stars:,} stars. This one does not need our help.")
                gh_id, full_name, stars = repo.github_id, repo.full_name, repo.stars
            else:
                raise RuleError("unchecked", "We could not check that project with GitHub. Try again in a minute.")

            if gh_id in seen_ids:
                raise RuleError("duplicate", "That one is in this batch twice.")
            seen_ids.add(gh_id)
            already = session.scalar(
                select(Contribution.id).where(
                    Contribution.user_id == user.id,
                    or_(func.lower(Contribution.full_name) == full_name.lower(), Contribution.github_id == gh_id),
                )
            )
            if already:
                raise RuleError("already_marked", "You have already marked this one.")
            if used >= limit:
                raise RuleError("daily_limit", f"That is today's {limit}. More tomorrow.")

            if repo is None:
                repo = repo_from_meta(meta, now)
                session.add(repo)
                session.flush()
            # The tick can only add caution: ownership is checked, not trusted.
            own = rules.owns_repo(user.login, full_name) or bool(item.get("is_owner"))
            needed = rules.looks_needed(own=own, standing=st)
            contribution = Contribution(
                user_id=user.id, repo_id=repo.id, github_id=gh_id, full_name=full_name, label=label,
                note=note, is_owner=own, stars_at_submit=stars, state=ContributionState.PENDING.value,
                looks_needed=needed, created_at=now,
            )
            session.add(contribution)
            session.flush()
            used += 1
            accepted.append({
                "id": contribution.id, "repo": full_name, "label": label, "state": contribution.state,
                "looks_needed": needed, "own": own, "new_to_pool": repo.source == "community" and repo.status == RepoStatus.UNKNOWN.value,
            })
        except RuleError as exc:
            refused.append({"repo": ref, "code": exc.code, "message": exc.message})

    return {
        "accepted": accepted,
        "refused": refused,
        "remaining_today": max(0, limit - used),
    }


def my_contributions(session: Session, user: User, limit: int, offset: int) -> tuple[list[dict], int]:
    total = session.scalar(select(func.count()).select_from(Contribution).where(Contribution.user_id == user.id)) or 0
    rows = session.scalars(
        select(Contribution).where(Contribution.user_id == user.id)
        .order_by(Contribution.created_at.desc(), Contribution.id.desc()).limit(limit).offset(offset)
    ).all()
    out = []
    for c in rows:
        looks = session.scalar(select(func.count()).select_from(Review).where(Review.contribution_id == c.id)) or 0
        out.append({
            "id": c.id, "repo": c.full_name, "label": c.label, "note": c.note, "own": bool(c.is_owner),
            "state": c.state, "looks_needed": c.looks_needed, "looks_received": looks,
            "created_at": iso(c.created_at), "decided_at": iso(c.decided_at),
        })
    return out, total


# ---------------------------------------------------------------------------
# The second look
# ---------------------------------------------------------------------------

def _review_candidates(session: Session, user: User):
    reviewed = select(Review.contribution_id).where(Review.user_id == user.id)
    my_names = select(func.lower(Contribution.full_name)).where(Contribution.user_id == user.id)
    look_counts = (
        select(Review.contribution_id, func.count().label("n")).group_by(Review.contribution_id).subquery()
    )
    return (
        select(Contribution)
        .outerjoin(look_counts, look_counts.c.contribution_id == Contribution.id)
        .where(
            Contribution.state.in_(rules.OPEN_STATES),
            Contribution.user_id != user.id,
            Contribution.id.not_in(reviewed),
            func.lower(Contribution.full_name).not_in(my_names),
            func.lower(Contribution.full_name).not_like(user.login.lower() + "/%"),
            func.coalesce(look_counts.c.n, 0) < rules.MAX_LOOKS,
        )
    )


def _check_look_allowance(session: Session, user: User, cfg: ContribConfig, now: datetime) -> None:
    check_can_contribute(user, cfg, now)
    limit, _ = _limit(user, standing(session, user.id), cfg, now)
    if _count_today(session, Review, user.id, now) >= limit:
        raise RuleError("daily_limit", f"That is today's {limit} looks. More tomorrow.")


def next_review(session: Session, user: User, cfg: ContribConfig, now: datetime,
                skip: tuple[int, ...] = (), rng: random.Random | None = None) -> dict | None:
    """A project somebody else labelled, without their label. None if nothing waits."""
    _check_look_allowance(session, user, cfg, now)
    q = _review_candidates(session, user)
    if skip:
        q = q.where(Contribution.id.not_in(list(skip)))
    # Disputes first, then the oldest. A random pick among the first few keeps
    # a friend from reliably catching your label straight after you raise it.
    q = q.order_by((Contribution.state == ContributionState.DISPUTED.value).desc(), Contribution.created_at, Contribution.id).limit(20)
    rows = session.scalars(q).all()
    if not rows:
        return None
    disputed = [c for c in rows if c.state == ContributionState.DISPUTED.value]
    pool = disputed or rows
    pick = (rng or random).choice(pool)
    repo = session.get(Repo, pick.repo_id) if pick.repo_id else None
    facts = facts_from_repo(repo) if repo is not None else {"full_name": pick.full_name, "url": f"https://github.com/{pick.full_name}"}
    return {"contribution_id": pick.id, "repo": facts}


def record_review(session: Session, user: User, contribution_id: int, label, note, cfg: ContribConfig,
                  now: datetime) -> dict:
    label = rules.check_label(label)
    note = rules.clean_note(note)
    _one_at_a_time(session, user)
    _check_look_allowance(session, user, cfg, now)
    c = session.scalar(_review_candidates(session, user).where(Contribution.id == contribution_id))
    if c is None:
        raise RuleError("not_reviewable", "That one is not yours to look at, or it has been decided already.")
    agrees = rules.side(label) == rules.side(c.label)
    session.add(Review(contribution_id=c.id, user_id=user.id, label=label, agrees=agrees, note=note, created_at=now))
    session.flush()
    effect = decide(session, c, now)
    return {"recorded": True, "agreed": agrees, "state": c.state, "effect": effect}


def decide(session: Session, c: Contribution, now: datetime) -> str | None:
    """Move a contribution along after a new look. Returns what happened to the repo, if anything."""
    labels = list(session.scalars(select(Review.label).where(Review.contribution_id == c.id).order_by(Review.id)))
    out = rules.evaluate(contributed_label=c.label, review_labels=labels, looks_needed=c.looks_needed)
    if out.state == c.state:
        return None
    c.state = out.state
    if out.state == ContributionState.CONFIRMED.value:
        c.decided_at = now
        effect = _apply(session, c, c.label, by="community", looks=len(labels), now=now)
        _award_for(session, c.user_id, now)
        return effect
    if out.state == ContributionState.REJECTED.value:
        c.decided_at = now
        winners = [lab for lab in labels if rules.side(lab) == out.winning_side]
        label = Counter(winners).most_common(1)[0][0]
        return _apply(session, c, label, by="community", looks=len(labels), now=now)
    return None


def _award_for(session: Session, user_id: int, now: datetime) -> None:
    session.flush()  # the sessions here do not autoflush; the count must see the new state
    confirmed = session.scalar(
        select(func.count()).select_from(Contribution)
        .where(Contribution.user_id == user_id, Contribution.state == ContributionState.CONFIRMED.value)
    ) or 0
    medal_ladder.award(session, user_id, confirmed, now)


def _apply(session: Session, c: Contribution, label: str, *, by: str, looks: int, now: datetime) -> str:
    """Put a decided label on the project, carefully. Returns 'applied', 'agrees' or 'conflict'."""
    repo = session.get(Repo, c.repo_id) if c.repo_id else None
    if repo is None:
        return "no_repo"
    current = _status(repo.status)
    if by == "maintainer":
        repo.status = label
        repo.classified_by = "maintainer"
        repo.reason = "Settled by a maintainer after a disagreement."
        repo.confidence = None
        repo.updated_at = now
        return "applied"
    if current == RepoStatus.UNKNOWN.value:
        repo.status = label
        repo.classified_by = "community"
        repo.reason = f"Labelled by a contributor and settled by {looks} second look{'s' if looks != 1 else ''}."
        repo.confidence = None
        repo.updated_at = now
        return "applied"
    if rules.side(current) == rules.side(label):
        return "agrees"
    return "conflict"


# ---------------------------------------------------------------------------
# Maintainers
# ---------------------------------------------------------------------------

def _looks(session: Session, contribution_id: int) -> list[dict]:
    rows = session.execute(
        select(Review, User.login).join(User, User.id == Review.user_id)
        .where(Review.contribution_id == contribution_id).order_by(Review.id)
    ).all()
    return [{"by": login, "label": r.label, "agrees": r.agrees, "note": r.note, "at": iso(r.created_at)} for r, login in rows]


def _require_maintainer(user: User) -> None:
    if not user.is_maintainer or user.is_banned:
        raise RuleError("not_maintainer", "Only maintainers can do that.")


def list_disputes(session: Session, maintainer: User) -> list[dict]:
    _require_maintainer(maintainer)
    rows = session.execute(
        select(Contribution, User.login).join(User, User.id == Contribution.user_id)
        .where(Contribution.state == ContributionState.DISPUTED.value).order_by(Contribution.created_at)
    ).all()
    out = []
    for c, login in rows:
        looks = _looks(session, c.id)
        out.append({
            "id": c.id, "repo": c.full_name, "label": c.label, "note": c.note, "by": login, "own": bool(c.is_owner),
            "looks": looks, "waiting_for_maintainer": len(looks) >= rules.MAX_LOOKS, "created_at": iso(c.created_at),
        })
    return out


def settle_dispute(session: Session, maintainer: User, contribution_id: int, label, now: datetime) -> dict:
    _require_maintainer(maintainer)
    label = rules.check_label(label)
    c = session.get(Contribution, contribution_id)
    if c is None or c.state not in rules.OPEN_STATES:
        raise RuleError("not_open", "That contribution is not open.")
    if c.user_id == maintainer.id:
        raise RuleError("own_contribution", "Someone else has to settle your own label.")
    c.state = (ContributionState.CONFIRMED.value if rules.side(label) == rules.side(c.label)
               else ContributionState.REJECTED.value)
    c.decided_at = now
    effect = _apply(session, c, label, by="maintainer", looks=0, now=now)
    if c.state == ContributionState.CONFIRMED.value:
        _award_for(session, c.user_id, now)
    return {"id": c.id, "state": c.state, "effect": effect}


def list_conflicts(session: Session, maintainer: User) -> list[dict]:
    """Confirmed labels that disagree with a verdict the project already had."""
    _require_maintainer(maintainer)
    rows = session.execute(
        select(Contribution, Repo).join(Repo, Repo.id == Contribution.repo_id)
        .where(
            Contribution.state == ContributionState.CONFIRMED.value,
            Repo.status != RepoStatus.UNKNOWN.value,
            or_(Repo.classified_by.is_(None), Repo.classified_by != "maintainer"),
        ).order_by(Contribution.decided_at)
    ).all()
    out = []
    for c, repo in rows:
        if rules.side(_status(repo.status)) == rules.side(c.label):
            continue
        out.append({
            "id": c.id, "repo": c.full_name, "community_label": c.label,
            "verdict": _status(repo.status), "verdict_by": repo.classified_by, "verdict_reason": repo.reason,
            "looks": _looks(session, c.id), "decided_at": iso(c.decided_at),
        })
    return out


def settle_conflict(session: Session, maintainer: User, contribution_id: int, label, now: datetime) -> dict:
    _require_maintainer(maintainer)
    label = rules.check_label(label)
    c = session.get(Contribution, contribution_id)
    if c is None or c.state != ContributionState.CONFIRMED.value or c.repo_id is None:
        raise RuleError("not_conflict", "That is not a confirmed label on a known project.")
    effect = _apply(session, c, label, by="maintainer", looks=0, now=now)
    return {"id": c.id, "repo": c.full_name, "status": label, "effect": effect}


def set_ban(session: Session, maintainer: User, login: str, banned: bool, now: datetime) -> dict:
    _require_maintainer(maintainer)
    target = session.scalar(
        select(User).where(func.lower(User.login) == login.lower(), User.github_id > 0).order_by(User.id)
    )
    if target is None:
        raise RuleError("no_user", "No account by that name.")
    if target.id == maintainer.id:
        raise RuleError("self", "You cannot ban yourself.")
    target.is_banned = banned
    closed = 0
    if banned:
        for c in session.scalars(
            select(Contribution).where(Contribution.user_id == target.id, Contribution.state.in_(rules.OPEN_STATES))
        ):
            c.state = ContributionState.REJECTED.value
            c.decided_at = now
            closed += 1
    return {"login": target.login, "banned": banned, "open_labels_rejected": closed}


# ---------------------------------------------------------------------------
# A person's own data
# ---------------------------------------------------------------------------

def export_user(session: Session, user: User) -> dict:
    contributions = session.scalars(select(Contribution).where(Contribution.user_id == user.id).order_by(Contribution.id)).all()
    reviews = session.execute(
        select(Review, Contribution.full_name).join(Contribution, Contribution.id == Review.contribution_id)
        .where(Review.user_id == user.id).order_by(Review.id)
    ).all()
    awards = session.scalars(select(MedalAward).where(MedalAward.user_id == user.id).order_by(MedalAward.id)).all()
    return {
        "account": {
            "github_id": user.github_id, "login": user.login, "avatar_url": user.avatar_url,
            "github_created_at": iso(user.github_created_at), "created_at": iso(user.created_at),
            "last_seen_at": iso(user.last_seen_at), "terms_version": user.terms_version,
            "terms_accepted_at": iso(user.terms_accepted_at), "is_banned": bool(user.is_banned),
            "is_maintainer": bool(user.is_maintainer),
        },
        "contributions": [
            {"id": c.id, "repo": c.full_name, "github_id": c.github_id, "label": c.label, "note": c.note,
             "own": bool(c.is_owner), "stars_at_submit": c.stars_at_submit, "state": c.state,
             "looks_needed": c.looks_needed, "created_at": iso(c.created_at), "decided_at": iso(c.decided_at)}
            for c in contributions
        ],
        "looks": [
            {"id": r.id, "contribution_id": r.contribution_id, "repo": name, "label": r.label, "agrees": r.agrees,
             "note": r.note, "created_at": iso(r.created_at)}
            for r, name in reviews
        ],
        "medals": [{"medal": a.medal, "awarded_at": iso(a.awarded_at)} for a in awards],
        "not_held": "No GitHub access token, no email address, no IP address.",
        "kept_if_you_delete": (
            "Your profile is wiped. One scrambled marker is kept, readable only by the server, so the same "
            "GitHub account is recognised if it comes back and cannot second its own labels."
        ),
    }


def delete_user(session: Session, user: User, now: datetime, *, tombstone_key: str = "") -> dict:
    """Remove the account and personal data; keep the labels, anonymised.

    The row stays so the labels keep a valid owner, but everything that could
    point at the person is wiped: the login becomes "deleted-<n>", free-text
    notes are cleared and the "my own project" tick is dropped (it would say
    who owns the repo). Medals go.

    The GitHub id is replaced by ``tombstone_id``: a negative number no
    sign-in can match directly, made from the id with the server secret. It
    is the one thing kept, and only so that the same GitHub account signing
    in again gets this row back instead of a clean slate (which would let it
    second its own labels). Without ``tombstone_key`` the placeholder is the
    plain negative row id and the row can never be matched again.
    """
    marker = -user.id
    if tombstone_key and user.github_id and user.github_id > 0:
        marker = tombstone_id(tombstone_key, user.github_id)
        if session.scalar(select(User.id).where(User.github_id == marker, User.id != user.id)) is not None:
            marker = -user.id  # an older row already stands for this person (the secret was changed and changed back)
    labels = session.scalar(select(func.count()).select_from(Contribution).where(Contribution.user_id == user.id)) or 0
    looks = session.scalar(select(func.count()).select_from(Review).where(Review.user_id == user.id)) or 0
    for c in session.scalars(select(Contribution).where(Contribution.user_id == user.id)):
        c.note = None
        c.is_owner = False
    for r in session.scalars(select(Review).where(Review.user_id == user.id)):
        r.note = None
    for a in session.scalars(select(MedalAward).where(MedalAward.user_id == user.id)):
        session.delete(a)
    user.github_id = marker
    user.login = f"deleted-{user.id}"
    user.avatar_url = None
    user.github_created_at = None
    user.last_seen_at = None
    user.terms_version = None
    user.terms_accepted_at = None
    user.is_maintainer = False
    session.flush()
    return {"deleted": True, "labels_kept_anonymously": labels, "looks_kept_anonymously": looks}
