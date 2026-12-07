"""The rules of contributing. Pure functions, no database, no HTTP.

Spec
====

Labels
    A contribution is one person's label for one project: MAINTAINED or
    COMPLETE (worth raising), ABANDONED, DEAD or GENERATED (leave it buried).
    Never UNKNOWN: a blank beats a guess, so "not sure" is simply not sent.
    One label per person per project.

What can be contributed
    A public, non-fork GitHub repository with at most ``contrib_max_stars``
    stars that has something in it (size above zero). Archived projects with
    content are allowed; they are often exactly what DEAD or COMPLETE means.
    The star ceiling is checked again on the server when the label arrives.

Who can contribute
    A signed-in person who is not banned, has accepted the current terms, and
    whose GitHub account is at least ``contrib_min_account_age_days`` old.

How much
    At most ``MAX_BATCH`` labels per batch. Per UTC day, ``contrib_daily_limit``
    labels, or ``contrib_new_account_daily_limit`` while the GitHub account is
    younger than ``contrib_new_account_days``. Second looks have the same daily
    allowance, counted separately. Notes are plain words: at most
    ``MAX_NOTE`` characters, no links, no markup.

The second look
    Each label waits for ``looks_needed`` other people to label the same
    project without seeing the first label. Agreement means the same side of
    the line (worth raising vs leave it buried), not the same word.
    - 1 look normally.
    - 2 looks for the contributor's own project. Ownership is checked against
      the repository owner; the "my own project" tick can add the extra look
      but cannot remove it.
    - 1 more look while the contributor's standing is low (see below).
    Nobody is handed their own contribution, a project they labelled
    themselves, a project they already looked at, or a repository they own.

States
    pending   -> confirmed  when ``looks_needed`` looks agree and none disagree.
    pending   -> disputed   as soon as one look disagrees.
    disputed  -> confirmed  when the contributor's side leads by ``SETTLE_LEAD``
                            votes (the contributor counts as one vote) and
                            at least ``looks_needed`` looks agree.
    disputed  -> rejected   when the other side leads by ``SETTLE_LEAD``.
    disputed stays disputed otherwise; after ``MAX_LOOKS`` looks it is no
    longer handed out and waits for a maintainer, who can settle any dispute
    at any time with a label of their own.

What a decision does to the project
    Confirmed: the contributed label becomes the project's status with
    ``classified_by='community'``, but only if the project has no verdict yet
    (status UNKNOWN). If it already has one (model, heuristic, legacy or an
    earlier community verdict) on the same side, nothing changes. On the
    other side, nothing is overwritten: both stay (the verdict on the repo,
    the label on the contribution) and the pair shows up in the maintainers'
    conflict list until a maintainer picks a status, which is then stored with
    ``classified_by='maintainer'`` and never overwritten by the community.
    Rejected by looks: the label most used by the winning looks is applied in
    the same careful way. A maintainer's settlement is applied directly.

Standing
    A person's agreement rate is the share of their decided labels (confirmed
    or rejected) that were confirmed. Once ``STANDING_MIN_DECIDED`` labels are
    decided and the rate is below ``STANDING_THRESHOLD``, their new labels
    need one extra look and their daily allowance drops to the new-account
    allowance. It recovers as soon as the rate does.

Medals
    Counted on confirmed labels only: a medal says a second person agreed,
    so raising junk earns nothing. Looks given are a separate tally shown
    beside it. Medals once awarded are kept.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta

from necromancer.db.models import ContributionState, RepoStatus

#: The five labels a person may give, in the order the page shows them.
LABELS: tuple[str, ...] = (
    RepoStatus.MAINTAINED.value,
    RepoStatus.COMPLETE.value,
    RepoStatus.ABANDONED.value,
    RepoStatus.DEAD.value,
    RepoStatus.GENERATED.value,
)
KEEP_LABELS = frozenset({RepoStatus.MAINTAINED.value, RepoStatus.COMPLETE.value})

MAX_BATCH = 25
MAX_NOTE = 500
SETTLE_LEAD = 2
MAX_LOOKS = 5
STANDING_MIN_DECIDED = 5
STANDING_THRESHOLD = 0.6

OPEN_STATES = (ContributionState.PENDING.value, ContributionState.DISPUTED.value)

_OWNER = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})"
_NAME = r"[A-Za-z0-9._-]{1,100}"
_PAIR_RE = re.compile(rf"^({_OWNER})/({_NAME})$")
_URL_RE = re.compile(
    rf"^(?:https?://)?(?:www\.)?github\.com/({_OWNER})/({_NAME})(?:[/?#].*)?$", re.IGNORECASE
)
_MARKUP_RE = re.compile(r"<\s*[a-zA-Z/!?]|&[a-zA-Z#][a-zA-Z0-9]*;")
_LINK_RE = re.compile(r"(https?://|www\.|\b[a-z0-9-]+\.(com|net|org|io|ru|xyz|top|info)\b)", re.IGNORECASE)


class RuleError(ValueError):
    """A rule said no. ``code`` is machine-readable, the message is for people."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def side(label: str | None) -> str | None:
    """'keep', 'bury', or None for no verdict."""
    if not label:
        return None
    value = getattr(label, "value", label)
    if value in KEEP_LABELS:
        return "keep"
    if value in LABELS:
        return "bury"
    return None


def check_label(label) -> str:
    value = str(label or "").strip().upper()
    if value not in LABELS:
        raise RuleError("bad_label", "Pick one of the five labels: MAINTAINED, COMPLETE, ABANDONED, DEAD or GENERATED.")
    return value


def parse_repo_ref(text: str) -> tuple[str, str]:
    """'owner/name' or a GitHub URL -> (owner, name). Raises RuleError."""
    raw = (text or "").strip()
    if not raw:
        raise RuleError("bad_repo", "Give a project as owner/name or a GitHub link.")
    if len(raw) > 300:
        raise RuleError("bad_repo", "That is too long to be a GitHub project.")
    m = _PAIR_RE.match(raw) or _URL_RE.match(raw)
    if not m:
        if "/" in raw and "github.com" not in raw.lower() and raw.lower().startswith(("http", "www.")):
            raise RuleError("not_github", "That is not a GitHub link. We only dig in one graveyard.")
        raise RuleError("bad_repo", "Give a project as owner/name or a GitHub link.")
    owner, name = m.group(1), m.group(2)
    if name.lower().endswith(".git"):
        name = name[:-4]
    if name in ("", ".", ".."):
        raise RuleError("bad_repo", "Give a project as owner/name or a GitHub link.")
    return owner, name


def clean_note(note) -> str | None:
    """Plain words only. Returns the cleaned note or None; raises RuleError."""
    if note is None:
        return None
    text = unicodedata.normalize("NFC", str(note))
    # Drop control characters but keep ordinary line breaks as spaces.
    text = "".join(" " if ch in "\r\n\t" else ch for ch in text if ch in "\r\n\t" or unicodedata.category(ch)[0] != "C")
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return None
    if len(text) > MAX_NOTE:
        raise RuleError("note_too_long", f"Keep the note under {MAX_NOTE} characters.")
    if _MARKUP_RE.search(text) or _LINK_RE.search(text):
        raise RuleError("note_not_plain", "Notes are plain words: no links, no markup.")
    return text


def refusal_reason(meta: dict, max_stars: int) -> tuple[str, str] | None:
    """Why a GitHub repository cannot be contributed, or None if it can.

    ``meta`` is the GitHub REST repository object (or the same keys).
    """
    if meta.get("private"):
        return "not_found", "GitHub has never heard of that one. Check the spelling."
    if meta.get("fork"):
        return "fork", "That is a fork. Mark the original instead."
    stars = int(meta.get("stargazers_count") or 0)
    if stars > max_stars:
        return "too_famous", f"{stars:,} stars. This one does not need our help."
    if int(meta.get("size") or 0) <= 0:
        if meta.get("archived"):
            return "empty", "Archived and empty. There is nothing here to raise."
        return "empty", "There is nothing in it yet. Nothing to raise."
    return None


def owns_repo(login: str | None, full_name: str) -> bool:
    if not login:
        return False
    return full_name.split("/", 1)[0].lower() == login.lower()


@dataclass(frozen=True)
class Standing:
    decided: int
    confirmed: int

    @property
    def rate(self) -> float | None:
        return self.confirmed / self.decided if self.decided else None

    @property
    def low(self) -> bool:
        return (
            self.decided >= STANDING_MIN_DECIDED
            and self.rate is not None
            and self.rate < STANDING_THRESHOLD
        )

    def as_dict(self) -> dict:
        return {
            "decided": self.decided,
            "confirmed": self.confirmed,
            "agreement_rate": round(self.rate, 3) if self.rate is not None else None,
            "extra_look": self.low,
            "rule": (
                f"Once {STANDING_MIN_DECIDED} of your labels are decided, if fewer than "
                f"{int(STANDING_THRESHOLD * 100)}% were upheld your new labels need an extra look "
                "and your daily allowance is the new-account one."
            ),
        }


def looks_needed(*, own: bool, standing: Standing) -> int:
    return 1 + (1 if own else 0) + (1 if standing.low else 0)


def account_age_days(github_created_at: datetime | None, now: datetime) -> int | None:
    if github_created_at is None:
        return None
    return max(0, (now - github_created_at).days)


def check_account(*, github_created_at: datetime | None, is_banned: bool, terms_ok: bool,
                  now: datetime, min_age_days: int) -> None:
    """Raise RuleError if this person may not contribute or look right now."""
    if is_banned:
        raise RuleError("banned", "This account is not allowed to contribute.")
    if not terms_ok:
        raise RuleError("terms", "Accept the current house rules first.")
    age = account_age_days(github_created_at, now)
    if age is None:
        raise RuleError("account_age", "We could not tell how old your GitHub account is. Sign in again.")
    if age < min_age_days:
        raise RuleError(
            "account_age",
            f"Your GitHub account is {age} day{'s' if age != 1 else ''} old. "
            f"It needs to be at least {min_age_days} days old to contribute.",
        )


def daily_limit(*, github_created_at: datetime | None, now: datetime, standing: Standing,
                limit: int, new_account_limit: int, new_account_days: int) -> tuple[int, str]:
    """(today's allowance, why)."""
    age = account_age_days(github_created_at, now)
    if age is not None and age < new_account_days:
        return min(limit, new_account_limit), f"GitHub accounts younger than {new_account_days} days get {new_account_limit} a day."
    if standing.low:
        return min(limit, new_account_limit), "Too many of your labels were overturned lately, so the allowance is lower for now."
    return limit, "The usual daily allowance."


def day_start(now: datetime) -> datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def next_day(now: datetime) -> datetime:
    return day_start(now) + timedelta(days=1)


@dataclass(frozen=True)
class Outcome:
    state: str
    winning_side: str | None = None  # side that won when the state is final


def evaluate(*, contributed_label: str, review_labels: list[str], looks_needed: int) -> Outcome:
    """Where a contribution stands after these looks (contributor's label plus reviewers')."""
    mine = side(contributed_label)
    agree = sum(1 for lab in review_labels if side(lab) == mine)
    disagree = len(review_labels) - agree
    if disagree == 0:
        if agree >= looks_needed:
            return Outcome(ContributionState.CONFIRMED.value, mine)
        return Outcome(ContributionState.PENDING.value)
    keep_votes = 1 + agree
    if keep_votes - disagree >= SETTLE_LEAD and agree >= looks_needed:
        return Outcome(ContributionState.CONFIRMED.value, mine)
    if disagree - keep_votes >= SETTLE_LEAD:
        return Outcome(ContributionState.REJECTED.value, "bury" if mine == "keep" else "keep")
    return Outcome(ContributionState.DISPUTED.value)
