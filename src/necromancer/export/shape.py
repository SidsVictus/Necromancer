"""The public shape of a repo and a domain, and the read functions the API uses.

The site data files and the HTTP API both hand out exactly this shape, so it
lives in one place. Every read function takes an optional ``session`` (tests
pass their own); without one it opens a short session of its own.
"""
import json
import re
from contextlib import contextmanager
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path

from sqlalchemy import false, func, not_, or_, select
from sqlalchemy.orm import Session

from necromancer.config import settings

from necromancer.db.models import ELIGIBLE_STATUSES, DailyFeed, Domain, Repo, RepoStatus
from necromancer.export.text import strip_emoji, clip, plain_sentence, prose_paragraphs, scrub_dashes, strip_inline

EXCERPT_MAX = 320
MAX_TOPICS = 8
MAX_KEYWORDS = 14

ELIGIBLE = [s.value for s in ELIGIBLE_STATUSES]

_STOPWORDS = set("""
a an and the of for to in on with without by from at as is are was were be been being it its this that these those
or not no but if then than so such into onto over under via your you our we us my me i he she they them their his her
can could will would should may might must do does did done has have had having just only also very more most less
any all some each every other another same own about after before while when where which who whom whose what why how
there here up down out off again further once both few many much new old one two three use used using uses make makes
made simple simply easy easily fast small tiny lightweight light based written library libraries package packages tool
tools project projects app application framework module modules plugin plugins support supports supported provide
provides providing implementation implements implemented etc via like way thing things set get let lets allow allows
written built build builds builder python javascript typescript rust golang node nodejs js ts py rs go lib awesome
official unofficial code source open github repo repository repositories collection list version
hacktoberfest
""".split())


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _today() -> date:
    return _now().date()


@contextmanager
def _session(session: Session | None):
    if session is not None:
        yield session
        return
    from necromancer.db.session import get_session, init_db

    init_db()
    with get_session() as s:
        yield s


def _loads(value):
    if not value:
        return None
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return None


def repo_slug(full_name: str) -> str:
    """'Owner/Some.Repo' -> 'owner-some-repo'."""
    return re.sub(r"[^a-z0-9]+", "-", (full_name or "").lower()).strip("-")


def slug_for_domain(domain: Domain | None) -> str | None:
    """A domain's slug: the stored one, else made from its name (or its id)."""
    if domain is None:
        return None
    return domain.slug or repo_slug(domain.name or "") or f"domain-{domain.id}"


@lru_cache(maxsize=1)
def curated() -> dict:
    """Hand-written epitaph, excerpt and keywords, keyed by lowercase full_name."""
    path = Path(__file__).with_name("curated.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k.lower(): v for k, v in (data.get("repos") or {}).items()}


def _status(repo: Repo) -> str:
    s = repo.status
    return s.value if isinstance(s, RepoStatus) else str(s or RepoStatus.UNKNOWN.value)


def _day(value) -> str | None:
    if not value:
        return None
    if isinstance(value, str):
        return value[:10]
    return value.strftime("%Y-%m-%d")


def topics_of(repo: Repo) -> list[str]:
    t = _loads(repo.topics)
    return [str(x) for x in t if x] if isinstance(t, list) else []


def epitaph(repo: Repo) -> str:
    """One plain sentence saying what it does: the LLM summary, else the cleaned description."""
    hand = curated().get((repo.full_name or "").lower())
    if hand and hand.get("epitaph"):
        return hand["epitaph"]
    name = (repo.full_name or "").split("/")[-1]
    if repo.summary and repo.summary.strip():
        return plain_sentence(repo.summary, limit=240)
    if repo.description and plain_sentence(repo.description, name=name):
        return plain_sentence(repo.description, name=name)
    # No description: the README's own first sentence, still the repo's words, not ours.
    paras = prose_paragraphs(repo.readme)
    return plain_sentence(paras[0], name=name) if paras else ""


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", strip_emoji(text or "").lower())


def excerpt(repo: Repo) -> str:
    """The first real prose of the README that adds something to the epitaph.

    Many READMEs open by repeating the description. Showing the same sentence
    twice on a card helps nobody, so a paragraph that only repeats the epitaph
    is skipped, and a paragraph that starts with it loses that opening.
    """
    hand = curated().get((repo.full_name or "").lower())
    if hand and hand.get("excerpt") is not None:
        return hand["excerpt"]
    said = _words(epitaph(repo))
    for para in prose_paragraphs(repo.readme)[:4]:
        # Emphasis marks and quotes wrapped round a whole paragraph are decoration.
        para = strip_emoji(para).strip().strip('_*"“” ').strip()
        words = _words(para)
        if not words:
            continue
        if said:
            new_words = [w for w in words if w not in set(said)]
            if len(new_words) < max(4, len(words) // 4):
                continue  # says nothing the epitaph did not
            if words[: len(said)] == said:
                # Drop the repeated opening sentence, keep what follows.
                rest = re.split(r"(?<=[.!?])\s+", para, maxsplit=1)
                para = rest[1].strip() if len(rest) == 2 else ""
                if len(para) < 40:
                    continue
        return clip(para, EXCERPT_MAX)
    return ""


def _name_words(name: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return [w.lower() for w in re.split(r"[^A-Za-z0-9]+", spaced) if w]


def keywords(repo: Repo) -> list[str]:
    """Search words: topics, then the name's parts, then distinctive description words."""
    hand = curated().get((repo.full_name or "").lower())
    if hand and hand.get("keywords"):
        return list(hand["keywords"])[:MAX_KEYWORDS]
    out: list[str] = []

    def add(word: str):
        w = word.lower().strip("-_. ")
        if len(w) < 2 or w in out or w in _STOPWORDS or w.isdigit():
            return
        out.append(w)

    name = (repo.full_name or "").split("/")[-1]
    for t in topics_of(repo):
        add(t)
    add(name.lower())
    for w in _name_words(name):
        if len(w) >= 3:
            add(w)
    desc = strip_inline(repo.description or "")
    for w in re.findall(r"[A-Za-z][A-Za-z0-9+#\-]{2,}", desc):
        add(w)
    return out[:MAX_KEYWORDS]


def public_repo(repo: Repo, domain_slug: str | None = None) -> dict:
    """A repo in the public shape the site and the API share."""
    full = repo.full_name or ""
    owner, _, name = full.partition("/")
    slug = domain_slug
    if slug is None and repo.domain_id is not None:
        try:
            slug = slug_for_domain(repo.domain)
        except Exception:  # detached object: the caller should have passed the slug
            slug = None
    # Other people's descriptions arrive with em and en dashes; the site shows none.
    return scrub_dashes({
        "id": repo_slug(full),
        "full_name": full,
        "owner": owner,
        "name": name,
        "url": f"https://github.com/{full}",
        "description": repo.description or "",
        "epitaph": epitaph(repo),
        "excerpt": excerpt(repo),
        "language": repo.language,
        "stars": int(repo.stars or 0),
        "license": repo.license or None,
        "size_kb": int(repo.size_kb or 0),
        "topics": topics_of(repo)[:MAX_TOPICS],
        "created": _day(repo.created_at),
        "last_push": _day(repo.pushed_at),
        "status": _status(repo),
        "domain": slug,
        "keywords": keywords(repo),
    })


def hidden_judge():
    """SQL: the verdict came from a judge whose answers may not be shown (settings.public_hidden_judges).

    Such a repo is treated everywhere on the site as not judged yet: never in the pool, the picks or the
    shelves, and counted as awaiting in the ledger.
    """
    prefixes = [p.strip() for p in (settings.public_hidden_judges or "").split(",") if p.strip()]
    if not prefixes:
        return false()
    by = func.coalesce(Repo.classified_by, "")
    return or_(*(by.like(f"{p}%") for p in prefixes))


def verdict_filter():
    """SQL conditions for repos whose verdict lets them be shown, whether or not GitHub still has them."""
    return (Repo.status.in_(ELIGIBLE), Repo.archived.is_(False), not_(hidden_judge()))


def eligible_filter():
    """SQL conditions for repos that may be shown to people (a repo gone from GitHub never is)."""
    return (*verdict_filter(), Repo.gone_at.is_(None))


def domain_slugs(session: Session) -> dict[int, str]:
    """{domain id: slug} for every domain."""
    return {d.id: slug_for_domain(d) for d in session.scalars(select(Domain))}


def _shape_many(session: Session, repos) -> list[dict]:
    slugs = domain_slugs(session)
    return [public_repo(r, slugs.get(r.domain_id)) for r in repos]


def get_repo(full_name: str, session: Session | None = None) -> dict | None:
    """One repo by 'owner/name' (any case), in the public shape; None if we do not have it."""
    with _session(session) as s:
        repo = s.scalars(select(Repo).where(func.lower(Repo.full_name) == (full_name or "").lower()).limit(1)).first()
        if repo is None:
            return None
        slugs = domain_slugs(s)
        return public_repo(repo, slugs.get(repo.domain_id))


def _eligible_counts(session: Session) -> dict[int, int]:
    rows = session.execute(
        select(Repo.domain_id, func.count()).where(*eligible_filter(), Repo.domain_id.is_not(None)).group_by(Repo.domain_id)
    ).all()
    return dict(rows)


def list_domains(session: Session | None = None) -> list[dict]:
    """Domains that hold at least one eligible repo, biggest first."""
    with _session(session) as s:
        counts = _eligible_counts(s)
        out = []
        for d in s.scalars(select(Domain)):
            n = counts.get(d.id, 0)
            if not n:
                continue
            kw = _loads(d.keywords)
            out.append({
                "id": slug_for_domain(d),
                "name": d.name,
                "blurb": d.blurb or d.description or "",
                "count": n,
                "keywords": [str(k) for k in kw][:12] if isinstance(kw, list) else [],
            })
        out.sort(key=lambda x: (-x["count"], x["name"] or ""))
        return out


def find_domain(session: Session, slug: str) -> Domain | None:
    for d in session.scalars(select(Domain)):
        if slug_for_domain(d) == slug:
            return d
    return None


def best_first():
    """Order: best craft score first, unscored last, then id for a stable order."""
    return (Repo.quality_score.is_(None), Repo.quality_score.desc(), Repo.id)


def domain_repos(slug: str, limit: int = 24, offset: int = 0, session: Session | None = None) -> tuple[list[dict], int]:
    """Eligible repos in a domain, best craft score first, and how many there are in all."""
    with _session(session) as s:
        d = find_domain(s, slug)
        if d is None:
            return [], 0
        where = (*eligible_filter(), Repo.domain_id == d.id)
        total = s.scalar(select(func.count()).select_from(Repo).where(*where)) or 0
        rows = s.scalars(select(Repo).where(*where).order_by(*best_first()).offset(max(0, offset)).limit(max(0, limit))).all()
        slug_ = slug_for_domain(d)
        return [public_repo(r, slug_) for r in rows], total


def feed_day(session: Session, day: date | None = None) -> date | None:
    """The newest day on or before ``day`` (default today, UTC) that has picks."""
    day = day or _today()
    end = datetime.combine(day, datetime.min.time())
    found = session.scalar(select(func.max(DailyFeed.date)).where(DailyFeed.date <= end))
    if found is None:
        return None
    return found.date() if isinstance(found, datetime) else datetime.fromisoformat(str(found)).date()


def get_feed(day: date | None = None, session: Session | None = None) -> dict | None:
    """The picks for ``day`` (or the newest earlier day): lead, five picks and the domain shelves."""
    from necromancer.resurfacing.picks import picks_for, shelves

    with _session(session) as s:
        found = feed_day(s, day)
        if found is None:
            return None
        rows = picks_for(s, found)
        slugs = domain_slugs(s)
        lead = next((r for slot, r in rows if slot == "lead"), None)
        picks = [r for slot, r in rows if slot != "lead"]
        shelf = shelves(s, found)
        return {
            "date": found.isoformat(),
            "lead": public_repo(lead, slugs.get(lead.domain_id)) if lead else None,
            "picks": [public_repo(r, slugs.get(r.domain_id)) for r in picks],
            "byDomain": {k: [public_repo(r, k) for r in v] for k, v in shelf.items()},
        }


VERDICT_NAMES = [
    (RepoStatus.MAINTAINED, "maintained", "Alive", True),
    (RepoStatus.COMPLETE, "complete", "Finished", True),
    (RepoStatus.ABANDONED, "abandoned", "Abandoned", False),
    (RepoStatus.DEAD, "dead", "Dead", False),
    (RepoStatus.GENERATED, "generated", "Generated", False),
    (RepoStatus.NOTHING_TO_READ, "unreadable", "Too little to judge", False),
    (RepoStatus.UNKNOWN, "awaiting", "Not checked yet", None),
]


def _fmt_int(n: int) -> str:
    return f"{n:,}"


def star_strata(session: Session) -> list[dict]:
    """Repos per star bucket, named the way the site's ledger shows them."""
    from necromancer.config import settings

    buckets = settings.star_bucket_list
    out = []
    for i, (lo, hi) in enumerate(buckets):
        q = select(func.count()).select_from(Repo).where(Repo.stars >= lo)
        q = q.where(Repo.stars < hi) if i < len(buckets) - 1 else q.where(Repo.stars <= hi)
        name = f"{_fmt_int(lo)} to {_fmt_int(hi)}" + (" stars" if i == 0 else "")
        out.append({"name": name, "count": session.scalar(q) or 0})
    if buckets:
        low = session.scalar(select(func.count()).select_from(Repo).where(Repo.stars < buckets[0][0])) or 0
        high = session.scalar(select(func.count()).select_from(Repo).where(Repo.stars > buckets[-1][1])) or 0
        if low:
            out.insert(0, {"name": f"under {_fmt_int(buckets[0][0])} stars", "count": low})
        if high:
            out.append({"name": f"over {_fmt_int(buckets[-1][1])}", "count": high})
    return out


def get_stats(session: Session | None = None) -> dict:
    """The ledger: how much has been dug up and what was found, in the shape the site reads."""
    with _session(session) as s:
        total = s.scalar(select(func.count()).select_from(Repo)) or 0
        hidden = hidden_judge()
        by_status = dict(s.execute(select(Repo.status, func.count()).where(not_(hidden)).group_by(Repo.status)).all())
        by_status = {(k.value if isinstance(k, RepoStatus) else str(k)): v for k, v in by_status.items()}
        # Verdicts the site may not show count as not judged yet.
        held_back = s.scalar(select(func.count()).select_from(Repo).where(hidden)) or 0
        if held_back:
            by_status[RepoStatus.UNKNOWN.value] = by_status.get(RepoStatus.UNKNOWN.value, 0) + held_back
        langs = s.execute(
            select(Repo.language, func.count()).where(Repo.language.is_not(None)).group_by(Repo.language)
        ).all()
        langs = sorted(langs, key=lambda x: (-x[1], x[0]))
        awaiting = by_status.get(RepoStatus.UNKNOWN.value, 0)
        eligible = s.scalar(select(func.count()).select_from(Repo).where(*eligible_filter())) or 0
        verdicts = []
        for status, vid, name, ok in VERDICT_NAMES:
            n = by_status.get(status.value, 0)
            if n or status in (RepoStatus.MAINTAINED, RepoStatus.COMPLETE, RepoStatus.UNKNOWN):
                verdicts.append({"id": vid, "name": name, "count": n, "eligible": ok})
        return {
            "snapshot": _today().isoformat(),
            "exhumed": total,
            "judged": total - awaiting,
            "awaiting": awaiting,
            "eligible": eligible,
            "languages": len(langs),
            "byLanguage": [{"name": n, "count": c} for n, c in langs],
            "byVerdict": verdicts,
            "byStratum": star_strata(s),
        }
