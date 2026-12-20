"""Trial local classifier: can a small fast model settle most repos so the Archivist reads only the rest?

Testing only. Nothing here touches production, and nothing writes to the
database: it is opened read only (``mode=ro``) and every query retries while
another process holds a write lock.

Target: the verdict of Nemotron 3.5 Bolt (the Archivist under test), taken
from the speed test in ``data/throughput/day1/answers.jsonl``. Each repo was
answered about 70 times there; its label is the majority status and the
majority kind of Bolt's usable answers. Show = MAINTAINED or COMPLETE.

Features are the evidence the Archivist prompt shows (agents/archivist.py),
turned into numbers, plus a sentence-transformers embedding (all-MiniLM-L6-v2)
of the same text the project embeds (embeddings/text.py), built WITHOUT the
"summary" field because that field is written by the Archivist itself and
would leak the answer.

Model (variant "stack", the default): logistic regressions on the embedding
give out-of-fold probabilities, which join the fact features in a
HistGradientBoosting model wrapped in CalibratedClassifierCV. Three of these:
show/hide (the one the settle rule uses), status and kind.

The 200 benchmark repos (data/benchmark_draw*.json) are never trained on,
tuned on, predicted or labelled here.

Commands (run from the project root):
  python tools/checks/trial_classifier.py train
  python tools/checks/trial_classifier.py predict --repos names.txt
  python tools/checks/trial_classifier.py test --repos names.txt
  python tools/checks/trial_classifier.py test --new        (every Bolt-judged row not trained on)
  python tools/checks/trial_classifier.py selftest

Everything is written under data/trial/classifier/.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import math
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

# Imported from the project directly. necromancer.config is NOT imported: it
# reads .env, which this tool must not touch. The database path is the
# project default (config.py: sqlite:///./data/necromancer.db).
from necromancer.embeddings.text import compose_embedding_text, latin_share  # noqa: E402
from necromancer.utils.heuristic_filter import (  # noqa: E402
    _contains_wip_markers,
    deprecation_notice,
)
from necromancer.utils.readme_stats import link_dump_reason, link_line_count, link_line_pct  # noqa: E402
from necromancer.utils.repo_kind import KINDS, find_kind  # noqa: E402

DB_PATH = ROOT / "data" / "necromancer.db"
ANSWERS = ROOT / "data" / "throughput" / "day1" / "answers.jsonl"
BENCH_FILES = [ROOT / "data" / "benchmark_draw.json", ROOT / "data" / "benchmark_draw_200.json"]
OUT_DIR = ROOT / "data" / "trial" / "classifier"
MODEL_FILE = OUT_DIR / "model.joblib"
EMBED_CACHE = OUT_DIR / "embeddings_cache.npz"

BOLT = "nvidia/nemotron-3.5-bolt-e4b"
SHOW = frozenset({"MAINTAINED", "COMPLETE"})
STATUSES = ["MAINTAINED", "COMPLETE", "ABANDONED", "DEAD", "GENERATED"]
KIND_NAMES = ["project", "script_output", "catalogue", "personal_or_site", "nothing"]
EMBED_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
CENSUS_RATE = 14.0  # repos per second the census needs to keep up with GitHub

THRESHOLDS = [0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.93, 0.95, 0.96, 0.97, 0.98, 0.985, 0.99, 0.995, 0.999]

COLUMNS = [
    "id", "full_name", "description", "stars", "language", "topics", "pushed_at", "created_at", "license",
    "size_kb", "archived", "readme", "file_tree", "deps", "forks", "open_issues", "closed_issues", "open_prs",
    "merged_prs", "releases_count", "last_release_at", "commits_last_year", "total_commits", "recent_issues",
    "readme_path", "is_fork", "homepage", "status", "classified_by", "analyzed_at", "last_error", "fetched_at",
]


def say(*parts) -> None:
    print(*parts, flush=True)


# ---------------------------------------------------------------------------
# Database, read only
# ---------------------------------------------------------------------------

def connect_ro(path: Path = DB_PATH) -> sqlite3.Connection:
    if not path.exists():
        raise SystemExit(f"database not found: {path}")
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def query(con: sqlite3.Connection, sql: str, params=(), tries: int = 120) -> list[sqlite3.Row]:
    """Run a read, retrying while another process holds the write lock."""
    for attempt in range(tries):
        try:
            return con.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if ("locked" in msg or "busy" in msg) and attempt < tries - 1:
                time.sleep(min(2.0, 0.2 * (attempt + 1)))
                continue
            raise
    return []


def load_rows(con: sqlite3.Connection, names: list[str] | None = None) -> dict[str, dict]:
    """Rows keyed by lower-case full_name. When a name has two rows the newest id wins."""
    cols = ", ".join(COLUMNS)
    out: dict[str, dict] = {}
    if names is None:
        batches = [query(con, f"SELECT {cols} FROM repos ORDER BY id")]
    else:
        uniq = sorted({n.lower() for n in names})
        batches = []
        for i in range(0, len(uniq), 400):
            chunk = uniq[i:i + 400]
            marks = ",".join("?" * len(chunk))
            batches.append(query(con, f"SELECT {cols} FROM repos WHERE lower(full_name) IN ({marks}) ORDER BY id",
                                 chunk))
    for batch in batches:
        for r in batch:
            out[r["full_name"].lower()] = dict(r)
    return out


# ---------------------------------------------------------------------------
# Labels from the speed test
# ---------------------------------------------------------------------------

def _as_utc(value) -> datetime | None:
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def load_labels(path: Path = ANSWERS, model: str = BOLT) -> tuple[dict[str, dict], dict]:
    """Per repo: majority status, majority kind, answer count, median answer time.

    Also returns Bolt's self agreement, which is the ceiling for any copy of it.
    """
    answers: dict[str, list[tuple[str, str, str]]] = collections.defaultdict(list)
    with open(path, encoding="utf-8") as f:
        for line in f:
            if model not in line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("model") != model or not r.get("usable") or r.get("status") not in STATUSES:
                continue
            answers[r["repo"]].append((r["status"], str(r.get("kind") or "").lower(), r.get("t") or ""))
    labels: dict[str, dict] = {}
    n_ans = unanimous = side_match = status_match = kind_match = 0
    for repo, rows in answers.items():
        st = collections.Counter(s for s, _, _ in rows).most_common(1)[0][0]
        kd = collections.Counter(k for _, k, _ in rows).most_common(1)[0][0]
        show = st in SHOW
        sides = [s in SHOW for s, _, _ in rows]
        unanimous += all(x == show for x in sides)
        n_ans += len(rows)
        side_match += sum(x == show for x in sides)
        status_match += sum(s == st for s, _, _ in rows)
        kind_match += sum(k == kd for _, k, _ in rows)
        times = sorted(t for _, _, t in rows if t)
        labels[repo] = {"status": st, "kind": kd, "show": show, "answers": len(rows),
                        "show_votes": sum(sides) / len(rows), "t": times[len(times) // 2] if times else None}
    ceiling = {
        "repos": len(labels), "answers": n_ans,
        "unanimous_side": unanimous / max(1, len(labels)),
        "answer_side_match": side_match / max(1, n_ans),
        "answer_status_match": status_match / max(1, n_ans),
        "answer_kind_match": kind_match / max(1, n_ans),
    }
    return labels, ceiling


def benchmark_names() -> set[str]:
    names: set[str] = set()
    for p in BENCH_FILES:
        if not p.exists():
            continue
        data = json.loads(p.read_text(encoding="utf-8"))
        for r in data.get("rows", []):
            if r.get("full_name"):
                names.add(r["full_name"].lower())
        for s in data.get("slots", []):
            if s.get("full_name"):
                names.add(s["full_name"].lower())
    return names


NO_KIND = "?"  # database verdicts carry a status but no kind
MIN_KIND = 10  # a kind with fewer training repos than this cannot be cross validated or calibrated


def clean_kind(kind: str, show: bool, rare: frozenset = frozenset()) -> str:
    """Kinds outside the prompt's five, or too rare to learn, fold into the nearest common kind."""
    if kind in KIND_NAMES and kind not in rare:
        return kind
    return "project" if show else "personal_or_site"


# ---------------------------------------------------------------------------
# Features: the Archivist's evidence as numbers
# ---------------------------------------------------------------------------

NAN = float("nan")
KIND_CODES = {name: i + 1 for i, name in enumerate(sorted(KINDS))}  # 0 = no finding
MANIFESTS = {"package.json", "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "cargo.toml", "go.mod",
             "pom.xml", "build.gradle", "build.gradle.kts", "gemfile", "composer.json", "cmakelists.txt", "makefile",
             "meson.build", "*.csproj", "*.sln", "package.swift", "pubspec.yaml", "mix.exs", "deno.json", "flake.nix"}
DATA_EXT = re.compile(r"\.(?:json|csv|txt|m3u8?|yaml|yml|list|conf|xml|tsv|dat)$", re.I)
WEB_EXT = re.compile(r"\.(?:html?|css|scss|md|markdown)$", re.I)
CODE_EXT = re.compile(r"\.(?:py|js|ts|tsx|jsx|go|rs|c|cc|cpp|h|hpp|java|kt|rb|php|cs|swift|lua|sh|zig|scala|ex|hs|dart|vue|svelte)$", re.I)


def _num(v) -> float:
    if v is None or v == "":
        return NAN
    try:
        return float(v)
    except (TypeError, ValueError):
        return NAN


def _log(v) -> float:
    x = _num(v)
    return math.log1p(max(0.0, x)) if not math.isnan(x) else NAN


def _days(value, ref: datetime) -> float:
    dt = _as_utc(value)
    if dt is None:
        return NAN
    return max(0.0, (ref - dt).total_seconds() / 86400.0)


def _json(raw):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return None


def _count_deps(value) -> int:
    if isinstance(value, dict):
        keys = [k for k in ("dependencies", "dev_dependencies", "devDependencies") if k in value]
        if keys:
            return sum(_count_deps(value[k]) for k in keys)
        return len(value)
    if isinstance(value, list):
        return len(value)
    return 0


def license_code(lic: str | None) -> int:
    if not lic:
        return 0
    s = lic.upper()
    if s == "NOASSERTION" or s == "OTHER":
        return 1
    if s.startswith("MIT") or s.startswith("APACHE") or s.startswith("BSD") or s in ("ISC", "UNLICENSE", "0BSD", "ZLIB"):
        return 2
    if "GPL" in s or s.startswith("MPL") or s.startswith("EPL"):
        return 3
    if s.startswith("CC"):
        return 4
    return 5


CATEGORICAL = {"language", "kind_rule", "heuristic", "license_kind"}


def facts(row: dict, ref: datetime) -> dict[str, float]:
    """One repo's evidence, the same fields the Archivist prompt shows."""
    readme = row.get("readme") or ""
    desc = " ".join((row.get("description") or "").split())
    topics = _json(row.get("topics"))
    topics = topics if isinstance(topics, list) else []
    full_name = row.get("full_name") or ""
    owner, _, name = full_name.partition("/")
    tree_raw = row.get("file_tree")
    tree = [t.strip() for t in tree_raw.split(",") if t.strip()] if tree_raw else []
    dirs = [t for t in tree if t.endswith("/")]
    files = [t for t in tree if not t.endswith("/")]
    low = {t.lower().rstrip("/") for t in tree}
    deps = _json(row.get("deps"))
    issues = _json(row.get("recent_issues"))
    if isinstance(issues, dict):
        issues = [v for vals in issues.values() if isinstance(vals, list) for v in vals]
    issues = issues if isinstance(issues, list) else None
    finding = find_kind(full_name, row.get("description"), row.get("topics"), readme, row.get("size_kb"))
    if row.get("archived"):
        heur = 1
    elif deprecation_notice(readme, row.get("description")):
        heur = 2
    elif link_dump_reason(readme):
        heur = 3
    else:
        heur = 0
    days_push = _days(row.get("pushed_at"), ref)
    days_created = _days(row.get("created_at"), ref)
    stars = _num(row.get("stars"))
    f = {
        "stars": _log(row.get("stars")),
        "forks": _log(row.get("forks")),
        "size_kb": _log(row.get("size_kb")),
        "open_issues": _log(row.get("open_issues")),
        "closed_issues": _log(row.get("closed_issues")),
        "open_prs": _log(row.get("open_prs")),
        "merged_prs": _log(row.get("merged_prs")),
        "releases": _log(row.get("releases_count")),
        "commits_year": _log(row.get("commits_last_year")),
        "commits_total": _log(row.get("total_commits")),
        "days_push": days_push,
        "days_created": days_created,
        "days_release": _days(row.get("last_release_at"), ref),
        "active_span_days": (days_created - days_push) if not (math.isnan(days_push) or math.isnan(days_created)) else NAN,
        "stars_per_year": math.log1p(stars / max(days_created / 365.0, 0.1)) if not (math.isnan(stars) or math.isnan(days_created)) else NAN,
        "forks_per_star": (_num(row.get("forks")) / max(stars, 1.0)) if not math.isnan(_num(row.get("forks"))) and not math.isnan(stars) else NAN,
        "archived": 1.0 if row.get("archived") else 0.0,
        "is_fork": _num(row.get("is_fork")),
        "has_homepage": 1.0 if row.get("homepage") else 0.0,
        "license_kind": float(license_code(row.get("license"))),
        "topics": float(len(topics)),
        "desc_chars": float(len(desc)),
        "desc_latin": latin_share(desc) if desc else NAN,
        "readme_chars": math.log1p(len(readme)),
        "readme_lines": math.log1p(len([x for x in readme.splitlines() if x.strip()])),
        "readme_latin": latin_share(readme[:2000]) if readme else NAN,
        "readme_link_pct": float(link_line_pct(readme)),
        "readme_link_lines": math.log1p(link_line_count(readme)),
        "readme_code_fences": float(readme.count("```") // 2),
        "readme_images": float(len(re.findall(r"!\[|<img", readme[:20000], re.I))),
        "wip_words": 1.0 if _contains_wip_markers(readme) else 0.0,
        "tree_known": 1.0 if tree_raw else 0.0,
        "tree_entries": float(len(tree)) if tree_raw else NAN,
        "tree_dirs": float(len(dirs)) if tree_raw else NAN,
        "tree_code_files": float(sum(bool(CODE_EXT.search(t)) for t in files)) if tree_raw else NAN,
        "tree_data_files": float(sum(bool(DATA_EXT.search(t)) for t in files)) if tree_raw else NAN,
        "tree_web_files": float(sum(bool(WEB_EXT.search(t)) for t in files)) if tree_raw else NAN,
        "tree_manifest": float(sum(1 for t in low if t in MANIFESTS or t.endswith((".csproj", ".sln")))) if tree_raw else NAN,
        "tree_github": 1.0 if ".github" in low else 0.0,
        "tree_tests": 1.0 if low & {"test", "tests", "spec", "__tests__", "testing"} else 0.0,
        "tree_src": 1.0 if low & {"src", "lib", "pkg", "cmd", "internal", "app"} else 0.0,
        "tree_docs": 1.0 if low & {"docs", "doc", "documentation"} else 0.0,
        "tree_examples": 1.0 if low & {"examples", "example", "demo", "samples"} else 0.0,
        "tree_site": 1.0 if low & {"_config.yml", "_posts", "index.html", "cname", "_layouts", "hugo.toml", "_site"} else 0.0,
        "deps_manifests": float(len(deps)) if isinstance(deps, dict) else 0.0,
        "deps_count": math.log1p(sum(_count_deps(v) for v in deps.values())) if isinstance(deps, dict) else 0.0,
        "recent_issues": float(len(issues)) if issues is not None else NAN,
        "recent_open": float(sum(1 for i in issues if isinstance(i, dict) and str(i.get("state", "")).lower() == "open")) if issues else NAN,
        "name_is_owner": 1.0 if owner and name.lower() == owner.lower() else 0.0,
        "name_len": float(len(name)),
        "kind_rule": float(KIND_CODES.get(finding.kind, 0) if finding else 0),
        "heuristic": float(heur),
    }
    return f


def embed_text(row: dict) -> str:
    """The project's embedding text, minus the Archivist's own summary (it would leak the answer)."""
    return compose_embedding_text({**row, "summary": None})


WORD_README_CHARS = 8000


def word_text(row: dict) -> str:
    """What the word reader sees: name, description, topics, file names and the README's start, any script.

    The embedding sees only the README's first couple of hundred words, as a gist; Bolt's reasons for hiding
    turn on plain words ("profile README", "GitHub Classroom", "test repository"), so these are counted too.
    """
    readme = (row.get("readme") or "")[:WORD_README_CHARS]
    tree = " ".join("tree_" + re.sub(r"\W+", "_", t.strip().lower())
                    for t in (row.get("file_tree") or "").split(",") if t.strip())
    topics = _json(row.get("topics"))
    topics = " ".join(str(t) for t in topics) if isinstance(topics, list) else ""
    return " ".join([re.sub(r"[-_/]", " ", row.get("full_name") or ""), row.get("description") or "", topics,
                     tree, readme])


class Featurizer:
    """Turns rows into the fact matrix. The language vocabulary is fixed at training time."""

    def __init__(self, languages: list[str]):
        self.languages = languages
        self.names: list[str] | None = None

    def matrix(self, rows: list[dict], refs: list[datetime]) -> np.ndarray:
        out = []
        for row, ref in zip(rows, refs):
            f = facts(row, ref)
            lang = row.get("language")
            f["language"] = float(self.languages.index(lang) + 2) if lang in self.languages else (0.0 if not lang else 1.0)
            if self.names is None:
                self.names = list(f)
            out.append([f[n] for n in self.names])
        return np.asarray(out, dtype=np.float64)

    def categorical_mask(self) -> list[bool]:
        return [n in CATEGORICAL for n in self.names]


# ---------------------------------------------------------------------------
# Embedding with a small cache under data/trial/classifier/
# ---------------------------------------------------------------------------

class Embedder:
    def __init__(self, device: str = "cpu", batch_size: int = 64):
        from sentence_transformers import SentenceTransformer

        try:
            self.model = SentenceTransformer(EMBED_MODEL, device=device, local_files_only=True)
        except Exception:
            say("model not in the local cache; fetching all-MiniLM-L6-v2 once")
            self.model = SentenceTransformer(EMBED_MODEL, device=device)
        self.batch_size = batch_size

    def encode(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 384), dtype=np.float32)
        v = self.model.encode(list(texts), batch_size=self.batch_size, convert_to_numpy=True,
                              normalize_embeddings=True, show_progress_bar=False)
        return np.asarray(v, dtype=np.float32)


def _text_key(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def embed_cached(texts: list[str], embedder_factory, cache_path: Path | None = EMBED_CACHE) -> tuple[np.ndarray, float, int]:
    """Embeddings for texts, reusing the cache. Returns (vectors, seconds spent encoding, texts encoded)."""
    cache: dict[str, np.ndarray] = {}
    if cache_path is not None and cache_path.exists():
        with np.load(cache_path, allow_pickle=False) as z:
            for k, v in zip(z["keys"], z["vecs"]):
                cache[str(k)] = v
    keys = [_text_key(t) for t in texts]
    todo = [i for i, k in enumerate(keys) if k not in cache]
    seconds = 0.0
    if todo:
        emb = embedder_factory()
        t0 = time.perf_counter()
        vecs = emb.encode([texts[i] for i in todo])
        seconds = time.perf_counter() - t0
        for i, v in zip(todo, vecs):
            cache[keys[i]] = v
        if cache_path is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            ks = list(cache)
            # Written beside and swapped in, so a run reading the cache never sees half a file.
            tmp = cache_path.with_name(cache_path.name + f".{time.time_ns()}.tmp")
            with open(tmp, "wb") as f:
                np.savez(f, keys=np.array(ks), vecs=np.stack([cache[k] for k in ks]))
            tmp.replace(cache_path)
    return np.stack([cache[k] for k in keys]) if keys else np.zeros((0, 384), np.float32), seconds, len(todo)


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------

def _hgb(cat_mask, seed: int):
    from sklearn.ensemble import HistGradientBoostingClassifier

    return HistGradientBoostingClassifier(
        learning_rate=0.05, max_iter=250, max_leaf_nodes=15, min_samples_leaf=20, l2_regularization=1.0,
        categorical_features=cat_mask, early_stopping=False, random_state=seed)


def _lr():
    from sklearn.linear_model import LogisticRegression

    return LogisticRegression(C=1.0, max_iter=3000)


class TrialModel:
    """Embedding logistic regressions stacked under calibrated gradient boosting.

    variant "stack": facts + out-of-fold LR probabilities from the embedding.
    variant "raw":   facts + the 384 embedding numbers themselves.
    variant "facts": facts only (to see what the text adds).
    variant "words": "stack" plus out-of-fold word-count (TF-IDF) regressions over word_text(): step 3, 11 Dec
                     2026, after a test on the fixed exam sorted repos clearly better with them (AUC 0.880 to 0.893).
    """

    WORD_TARGETS = ("show", "status")

    TARGETS = ("show", "status", "kind")

    def __init__(self, variant: str = "stack", seed: int = 7):
        self.variant = variant
        self.seed = seed
        self.lrs: dict = {}
        self.models: dict = {}
        self.classes: dict = {}
        self.cat_mask: list[bool] = []
        self.vec = None
        self.word_lrs: dict = {}

    def _word_block(self, words, ys: dict | None, fit: bool) -> np.ndarray:
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.linear_model import LogisticRegression
        from sklearn.model_selection import StratifiedKFold, cross_val_predict

        def lr():
            return LogisticRegression(C=4.0, max_iter=3000)

        if fit:
            self.vec = TfidfVectorizer(token_pattern=r"(?u)\b\w\w+\b", ngram_range=(1, 2), min_df=3,
                                       max_features=150000, sublinear_tf=True, dtype=np.float32)
            T = self.vec.fit_transform(words)
        else:
            T = self.vec.transform(words)
        cols = []
        for tgt in self.WORD_TARGETS:
            if fit:
                mask = self._mask(ys, tgt)
                cv = StratifiedKFold(5, shuffle=True, random_state=self.seed)
                self.word_lrs[tgt] = lr().fit(T[mask], ys[tgt][mask])
                p = self.word_lrs[tgt].predict_proba(T)
                p[mask] = cross_val_predict(lr(), T[mask], ys[tgt][mask], cv=cv, method="predict_proba")
            else:
                p = self.word_lrs[tgt].predict_proba(T)
            cols.append(p[:, 1:] if p.shape[1] == 2 else p)
        return np.hstack(cols)

    def _lr_block(self, emb: np.ndarray, ys: dict, fit: bool) -> np.ndarray:
        from sklearn.model_selection import StratifiedKFold, cross_val_predict

        cols = []
        for tgt in self.TARGETS:
            if fit:
                # rows without a label for this target (kind for database verdicts) get the
                # prediction of a regression that never saw them, which is out of fold too
                mask = self._mask(ys, tgt)
                cv = StratifiedKFold(5, shuffle=True, random_state=self.seed)
                self.lrs[tgt] = _lr().fit(emb[mask], ys[tgt][mask])
                p = self.lrs[tgt].predict_proba(emb)
                p[mask] = cross_val_predict(_lr(), emb[mask], ys[tgt][mask], cv=cv, method="predict_proba")
            else:
                p = self.lrs[tgt].predict_proba(emb)
            cols.append(p[:, 1:] if p.shape[1] == 2 else p)
        return np.hstack(cols)

    @staticmethod
    def _mask(ys: dict, tgt: str) -> np.ndarray:
        m = ys.get(f"{tgt}_mask")
        return np.ones(len(ys[tgt]), dtype=bool) if m is None else m

    def _design(self, X: np.ndarray, emb: np.ndarray, ys: dict | None, fit: bool, words=None) -> np.ndarray:
        if self.variant == "facts":
            return X
        if self.variant == "raw":
            return np.hstack([X, emb])
        if self.variant == "words":
            if words is None:
                raise ValueError("the words variant needs word_text() for every row")
            return np.hstack([X, self._lr_block(emb, ys, fit), self._word_block(words, ys, fit)])
        return np.hstack([X, self._lr_block(emb, ys, fit)])

    def fit(self, X: np.ndarray, emb: np.ndarray, ys: dict, cat_mask: list[bool], words=None) -> "TrialModel":
        from sklearn.calibration import CalibratedClassifierCV

        D = self._design(X, emb, ys, fit=True, words=words)
        extra = D.shape[1] - X.shape[1]
        # a column with no value at all breaks HistGB's binning; it carries nothing anyway
        self.keep = ~np.all(np.isnan(D), axis=0)
        D = D[:, self.keep]
        self.cat_mask = [c for c, k in zip(list(cat_mask) + [False] * extra, self.keep) if k]
        for tgt in self.TARGETS:
            mask = self._mask(ys, tgt)
            method = "isotonic" if tgt == "show" else "sigmoid"
            m = CalibratedClassifierCV(_hgb(self.cat_mask, self.seed), method=method, cv=5)
            m.fit(D[mask], ys[tgt][mask])
            self.models[tgt] = m
            self.classes[tgt] = list(m.classes_)
        return self

    def predict_proba(self, X: np.ndarray, emb: np.ndarray, words=None) -> dict[str, np.ndarray]:
        D = self._design(X, emb, None, fit=False, words=words)[:, self.keep]
        return {tgt: self.models[tgt].predict_proba(D) for tgt in self.TARGETS}


def show_prob(model: TrialModel, probs: dict) -> np.ndarray:
    classes = model.classes["show"]
    return probs["show"][:, classes.index(1)] if 1 in classes else np.zeros(len(probs["show"]))


# ---------------------------------------------------------------------------
# Measuring: the settle table
# ---------------------------------------------------------------------------

def settle_table(p_show: np.ndarray, bolt_show: np.ndarray, status_pred=None, status_true=None,
                 kind_pred=None, kind_true=None, thresholds=THRESHOLDS) -> list[dict]:
    conf = np.maximum(p_show, 1 - p_show)
    pred = p_show >= 0.5
    n = len(p_show)
    rows = []
    for t in thresholds:
        s = conf >= t
        k = int(s.sum())
        agree = (pred[s] == bolt_show[s])
        settled_hide = s & ~pred
        row = {
            "t": t, "settled": k, "share": k / n if n else 0.0,
            "agree": float(agree.mean()) if k else float("nan"),
            "always_show_on_settled": float(bolt_show[s].mean()) if k else float("nan"),
            "settled_hide": int(settled_hide.sum()),
            "settled_hide_bolt_agrees": int((settled_hide & ~bolt_show).sum()),
            "bolt_hide_settled_show": int((s & pred & ~bolt_show).sum()),
            "bolt_hide_total": int((~bolt_show).sum()),
            "to_judge": n - k,
            "to_judge_bolt_hide": int((~s & ~bolt_show).sum()),
        }
        if status_pred is not None and k:
            row["status_acc"] = float((status_pred[s] == status_true[s]).mean())
            row["status_base"] = float((status_true[s] == "MAINTAINED").mean())
        if kind_pred is not None:
            ks = s & (kind_true != NO_KIND)
            if ks.any():
                row["kind_acc"] = float((kind_pred[ks] == kind_true[ks]).mean())
                row["kind_base"] = float((kind_true[ks] == "project").mean())
        rows.append(row)
    return rows


def share_at_leak(p_show: np.ndarray, bolt_show: np.ndarray, max_leak: float) -> tuple[float, float]:
    """Largest settled share where Bolt hides settled as show stay at or under max_leak of all Bolt hides.

    This is the cut that matters here: with 96% show, agreement is easy, letting junk through unread is the cost.
    """
    hides = int((~bolt_show).sum())
    if hides == 0:
        return float("nan"), float("nan")
    conf = np.maximum(p_show, 1 - p_show)
    leak_row = (p_show >= 0.5) & ~bolt_show
    best_share, best_t = 0.0, 1.0
    for t in sorted(set(np.round(conf, 4).tolist()) | {1.0}):
        s = conf >= t
        if leak_row[s].sum() <= max_leak * hides:
            best_share, best_t = float(s.mean()), float(t)
            break
    return best_share, best_t


def share_at_leak_sure(p_show: np.ndarray, bolt_show: np.ndarray, max_leak: float, sure: float) -> tuple[float, float]:
    """Like share_at_leak, with a safety margin: the loosest line where we are `sure` (e.g. 0.9) that the true
    share of Bolt's hides slipping through stays at or under max_leak (one-sided Clopper-Pearson bound).

    A set of 3,000 census repos holds only about 260 hides, so a line set where the slips merely look like 5%
    lands wherever that set's luck puts it: on the fixed exam such lines let 7 to 14% through (11 Dec 2026).
    """
    from scipy.stats import beta

    hides = int((~bolt_show).sum())
    if hides == 0:
        return float("nan"), float("nan")
    conf = np.maximum(p_show, 1 - p_show)
    leak_row = (p_show >= 0.5) & ~bolt_show
    for t in sorted(set(np.round(conf, 4).tolist()) | {1.0}):
        s = conf >= t
        k = int(leak_row[s].sum())
        if k < hides and beta.ppf(sure, k + 1, hides - k) <= max_leak:
            return float(s.mean()), float(t)
    return 0.0, 1.0


PUSH_BANDS = [("pushed under 90 days ago", 0, 90), ("90 days to 1 year", 90, 365),
              ("1 to 3 years", 365, 1095), ("over 3 years", 1095, 10 ** 6)]


def band_table(p_show: np.ndarray, bolt_show: np.ndarray, days: np.ndarray, cuts: list[tuple[str, float]]) -> str:
    """The settle numbers split by how long ago the repo was last pushed."""
    lines = []
    for name, lo, hi in PUSH_BANDS + [("push date unknown", -1, -1)]:
        m = np.isnan(days) if lo < 0 else (days >= lo) & (days < hi)
        n = int(m.sum())
        if not n:
            lines.append(f"  {name:<26} no repos")
            continue
        hides = int((~bolt_show[m]).sum())
        lines.append(f"  {name:<26} {n:>5} repos, Bolt hides {hides} ({pct(hides / n)}); always show agrees {pct(1 - hides / n)}")
        for cname, t in cuts:
            r = settle_table(p_show[m], bolt_show[m], thresholds=[t])[0]
            lines.append(f"      {cname:<14} settled {pct(r['share']):>6}, agreement {pct(r['agree'], 2):>7} "
                         f"(always show on them {pct(r['always_show_on_settled'], 2):>7}); hides settled as hide "
                         f"{r['settled_hide_bolt_agrees']}, as show {r['bolt_hide_settled_show']}, left {r['to_judge_bolt_hide']}; "
                         f"good repos settled as hide {r['settled_hide'] - r['settled_hide_bolt_agrees']}")
    return "\n".join(lines)


def share_at_agreement(p_show: np.ndarray, bolt_show: np.ndarray, target: float) -> tuple[float, float, int]:
    """Largest settled share whose agreement with Bolt is at least target, and the threshold that gives it."""
    conf = np.maximum(p_show, 1 - p_show)
    pred = p_show >= 0.5
    order = np.argsort(-conf, kind="stable")
    ok = (pred == bolt_show)[order].astype(float)
    cum = np.cumsum(ok) / np.arange(1, len(ok) + 1)
    best_k = 0
    cs = conf[order]
    for k in range(len(ok), 0, -1):
        # only cut where the confidence changes, so the cut is a real threshold
        if k < len(ok) and cs[k] == cs[k - 1]:
            continue
        if cum[k - 1] >= target:
            best_k = k
            break
    if best_k == 0:
        return 0.0, 1.0, 0
    return best_k / len(ok), float(cs[best_k - 1]), best_k


def pct(x, d=1) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "-"
    return f"{100 * x:.{d}f}%"


def format_table(rows: list[dict], with_status: bool = True) -> str:
    head = (f"{'t':>6} {'settled':>8} {'share':>7} {'agree':>7} {'alw-show':>8} | {'set.hide':>8} {'hide ok':>7} "
            f"{'hide->show':>10} | {'to judge':>8} {'of them hide':>12}")
    if with_status:
        head += f" | {'status':>7} {'base':>6} {'kind':>7} {'base':>6}"
    lines = [head, "-" * len(head)]
    for r in rows:
        line = (f"{r['t']:>6.3f} {r['settled']:>8} {pct(r['share']):>7} {pct(r['agree'], 2):>7} "
                f"{pct(r['always_show_on_settled'], 2):>8} | {r['settled_hide']:>8} {r['settled_hide_bolt_agrees']:>7} "
                f"{r['bolt_hide_settled_show']:>10} | {r['to_judge']:>8} {r['to_judge_bolt_hide']:>12}")
        if with_status:
            line += (f" | {pct(r.get('status_acc')):>7} {pct(r.get('status_base')):>6} "
                     f"{pct(r.get('kind_acc')):>7} {pct(r.get('kind_base')):>6}")
        lines.append(line)
    return "\n".join(lines)


TABLE_KEY = """Columns:
  t            settle rule: the classifier settles a repo when max(P(show), P(hide)) >= t
  settled      repos settled (share = of all repos in the set); the rest go to the Archivist
  agree        settled repos where the classifier's show/hide matches Bolt
  alw-show     what "always show" would score on the SAME settled repos (Bolt's show share there)
  set.hide     repos settled as hide; hide ok = how many of those Bolt also hides
  hide->show   repos Bolt hides that the classifier settled as show (the costly mistake: junk shown unread)
  to judge     repos left for the Archivist; of them hide = Bolt hides among them (where the hides went)
  status/kind  top-class accuracy on the settled repos against Bolt's majority status / kind;
               base = "always MAINTAINED" / "always project" on the same settled repos"""


# ---------------------------------------------------------------------------
# Assembling a data set
# ---------------------------------------------------------------------------

def build_dataset(con, labels: dict[str, dict], exclude: set[str]) -> tuple[list[dict], list[dict], dict]:
    names = [n for n in labels if n.lower() not in exclude]
    rows = load_rows(con, names)
    kept_rows, kept_labels = [], []
    missing = 0
    for n in names:
        r = rows.get(n.lower())
        if r is None:
            missing += 1
            continue
        kept_rows.append(r)
        kept_labels.append(labels[n])
    info = {"labelled": len(labels), "excluded_benchmark": sum(1 for n in labels if n.lower() in exclude),
            "missing_from_db": missing, "used": len(kept_rows)}
    return kept_rows, kept_labels, info


def targets(lbls: list[dict]) -> dict[str, np.ndarray]:
    counts = collections.Counter(l["kind"] for l in lbls if l["kind"] is not None)
    rare = frozenset(k for k, c in counts.items() if c < MIN_KIND)
    kind = np.array([NO_KIND if l["kind"] is None else clean_kind(l["kind"], l["show"], rare) for l in lbls])
    return {
        "show": np.array([1 if l["show"] else 0 for l in lbls]),
        "status": np.array([l["status"] for l in lbls]),
        "kind": kind,
        "kind_mask": kind != NO_KIND,
    }


def top_language(rows: list[dict], k: int = 30) -> list[str]:
    c = collections.Counter(r.get("language") for r in rows if r.get("language"))
    return [lang for lang, _ in c.most_common(k)]


# ---------------------------------------------------------------------------
# train
# ---------------------------------------------------------------------------

def cross_validate(X, emb, ys, cat_mask, variant: str, folds: int = 5, seed: int = 7, words=None) -> dict:
    from sklearn.model_selection import StratifiedKFold

    words = np.array(words, dtype=object) if words is not None else None

    n = len(ys["show"])
    p_show = np.zeros(n)
    status_pred = np.empty(n, dtype=object)
    kind_pred = np.empty(n, dtype=object)
    skf = StratifiedKFold(folds, shuffle=True, random_state=seed)
    for i, (tr, te) in enumerate(skf.split(X, ys["status"])):
        t0 = time.perf_counter()
        m = TrialModel(variant, seed).fit(X[tr], emb[tr], {k: v[tr] for k, v in ys.items()}, cat_mask,
                                          words=None if words is None else words[tr])
        pr = m.predict_proba(X[te], emb[te], words=None if words is None else words[te])
        p_show[te] = show_prob(m, pr)
        status_pred[te] = np.array(m.classes["status"], dtype=object)[pr["status"].argmax(1)]
        kind_pred[te] = np.array(m.classes["kind"], dtype=object)[pr["kind"].argmax(1)]
        say(f"  {variant} fold {i + 1}/{folds} done in {time.perf_counter() - t0:.0f}s")
    return {"p_show": p_show, "status_pred": status_pred, "kind_pred": kind_pred}


def summarize_cv(name: str, cv: dict, ys: dict) -> dict:
    bolt_show = ys["show"].astype(bool)
    s98, t98, _ = share_at_agreement(cv["p_show"], bolt_show, 0.98)
    s99, t99, _ = share_at_agreement(cv["p_show"], bolt_show, 0.99)
    from sklearn.metrics import brier_score_loss, roc_auc_score

    l5, tl5 = share_at_leak(cv["p_show"], bolt_show, 0.05)
    l2, tl2 = share_at_leak(cv["p_show"], bolt_show, 0.02)
    return {"name": name, "share98": s98, "t98": t98, "share99": s99, "t99": t99,
            "leak5": l5, "t_leak5": tl5, "leak2": l2, "t_leak2": tl2,
            "auc": roc_auc_score(bolt_show, cv["p_show"]), "brier": brier_score_loss(bolt_show, cv["p_show"]),
            "acc": float(((cv["p_show"] >= 0.5) == bolt_show).mean())}


def speed_test(con, rows: list[dict], feat: Featurizer, model: TrialModel, n: int = 1000) -> dict:
    import torch

    sample = rows[:n]
    names = [r["full_name"] for r in sample]
    now = datetime.now(timezone.utc)
    out: dict = {"n": len(sample), "cuda": bool(torch.cuda.is_available()), "torch": torch.__version__,
                 "threads": torch.get_num_threads()}
    t0 = time.perf_counter()
    fresh = load_rows(con, names)
    out["db_read_rps"] = len(fresh) / (time.perf_counter() - t0)
    t0 = time.perf_counter()
    X = feat.matrix(sample, [now] * len(sample))
    out["facts_rps"] = len(sample) / (time.perf_counter() - t0)
    t0 = time.perf_counter()
    texts = [embed_text(r) for r in sample]
    out["text_rps"] = len(sample) / (time.perf_counter() - t0)
    emb_model = Embedder("cpu", batch_size=64)
    emb_model.encode(texts[:64])  # warm up
    t0 = time.perf_counter()
    E = emb_model.encode(texts)
    out["embed_cpu_rps"] = len(sample) / (time.perf_counter() - t0)
    if out["cuda"]:
        g = Embedder("cuda", batch_size=128)
        g.encode(texts[:64])
        t0 = time.perf_counter()
        g.encode(texts)
        out["embed_gpu_rps"] = len(sample) / (time.perf_counter() - t0)
    W = [word_text(r) for r in sample] if model.variant == "words" else None
    t0 = time.perf_counter()
    model.predict_proba(X, E, W)
    out["predict_rps"] = len(sample) / (time.perf_counter() - t0)
    t0 = time.perf_counter()
    for i in range(min(100, len(sample))):
        model.predict_proba(X[i:i + 1], E[i:i + 1], None if W is None else W[i:i + 1])
    out["predict_one_rps"] = min(100, len(sample)) / (time.perf_counter() - t0)
    serial = 1.0 / (1 / out["facts_rps"] + 1 / out["text_rps"] + 1 / out["embed_cpu_rps"] + 1 / out["predict_rps"])
    out["end_to_end_cpu_rps"] = serial
    return out


def cmd_train(args) -> None:
    import joblib

    out_dir = Path(args.out_dir) if args.out_dir else OUT_DIR
    if out_dir.resolve() != OUT_DIR.resolve() and OUT_DIR.resolve() not in out_dir.resolve().parents:
        raise SystemExit(f"outputs go under {OUT_DIR}")
    out_dir.mkdir(parents=True, exist_ok=True)
    model_file = out_dir / MODEL_FILE.name
    t_start = time.perf_counter()
    if args.answers.lower() == "none":
        # Train on saved database verdicts only (--with-db-verdicts), for example Gemini's (20 Dec 2026).
        labels, ceiling = {}, {}
    else:
        say("reading Bolt's answers ...")
        labels, ceiling = load_labels(Path(args.answers))
    bench = benchmark_names()
    # The fixed exam: repos no model may train on, so every model can sit the same exam fairly.
    holdout = {n.lower() for n in read_names(args.holdout)} if args.holdout else set()
    calibration: dict[str, dict] = {}
    con = connect_ro(Path(args.db))
    for l in labels.values():
        l["source"] = "answers"
    info_db = {"db_verdicts": 0, "db_held": 0}
    if args.with_db_verdicts:
        # Bolt's single saved verdicts from the live run. They cover every push age, which the
        # speed test did not (it only had repos pushed in the days before it ran).
        answered = {n.lower() for n in labels}
        saved = bolt_verdicts(con_pre := connect_ro(Path(args.db)), args.judge)
        if args.max_db_verdicts is not None:
            # The earliest N verdicts only: rebuilds what an earlier, smaller model could have learned from.
            early = sorted((k for k, v in saved.items() if v["t"] and k not in answered and k not in bench
                            and k not in holdout), key=lambda k: _as_utc(saved[k]["t"]))
            saved = {k: saved[k] for k in early[:args.max_db_verdicts]}
        if args.calibrate_file:
            # A fixed random set (trial_fixed_exam.py calibration). The newest verdicts stopped being a fair
            # sample once Bolt judged the classifier's unsure repos first (11 Dec 2026).
            calibration = {k: saved[k] for k in (n.lower() for n in read_names(args.calibrate_file))
                           if k in saved and k not in answered and k not in bench and k not in holdout}
        elif args.calibrate:
            # The safe line is set on repos the final model never saw: the newest census verdicts. A line set
            # on cross-validation scores drifted, because the final model, fitted on all the data, scores
            # differently from the fold models (on the fixed exam it let 5 to 10% of Bolt's hides through).
            src = {r["k"]: r["source"] for r in query(con_pre, "SELECT lower(full_name) AS k, source FROM repos")}
            newest = sorted((k for k, v in saved.items() if v["t"] and src.get(k) == "census-trial"
                             and k not in answered and k not in bench and k not in holdout),
                            key=lambda k: _as_utc(saved[k]["t"]), reverse=True)
            calibration = {k: saved[k] for k in newest[:args.calibrate]}
        kinds = gemini_kinds() if "gemini" in args.judge else {}
        for key, v in saved.items():
            if key in answered or key in bench or key in holdout or key in calibration:
                continue
            labels[v["name"]] = {"status": v["status"], "kind": kinds.get(key), "show": v["status"] in SHOW, "answers": 1,
                                 "show_votes": 1.0 if v["status"] in SHOW else 0.0, "t": v["t"], "source": "db"}
            info_db["db_verdicts"] += 1
            info_db["db_held"] += v["held"]
        con_pre.close()
    rows, lbls, info = build_dataset(con, labels, bench | holdout | set(calibration))
    info.update(info_db)
    info["holdout"] = len(holdout)
    say(f"labelled {info['labelled']} ({info['db_verdicts']} from saved database verdicts), benchmark excluded "
        f"{info['excluded_benchmark']}, not in database {info['missing_from_db']}, used {info['used']}")
    ys = targets(lbls)
    refs = [_as_utc(l["t"]) or datetime.now(timezone.utc) for l in lbls]
    feat = Featurizer(top_language(rows))
    t0 = time.perf_counter()
    X = feat.matrix(rows, refs)
    facts_s = time.perf_counter() - t0
    cat_mask = feat.categorical_mask()
    say(f"facts: {X.shape[1]} columns for {len(rows)} repos in {facts_s:.1f}s")
    texts = [embed_text(r) for r in rows]
    emb, emb_s, emb_n = embed_cached(texts, lambda: Embedder("cpu"))
    words = [word_text(r) for r in rows]
    say(f"embeddings: {emb_n} encoded fresh in {emb_s:.1f}s, {len(texts) - emb_n} from cache")

    variants = [v.strip() for v in args.variants.split(",") if v.strip()]
    results, cvs = [], {}
    for v in variants:
        say(f"cross validation, variant {v} ...")
        cvs[v] = cross_validate(X, emb, ys, cat_mask, v, folds=5, seed=args.seed,
                                words=words if v == "words" else None)
        results.append(summarize_cv(v, cvs[v], ys))
    chosen = args.variant if args.variant in cvs else max(results, key=lambda r: (r["leak5"], r["auc"]))["name"]
    cv = cvs[chosen]
    say(f"chosen variant: {chosen}; fitting on all {len(rows)} repos ...")
    model = TrialModel(chosen, args.seed).fit(X, emb, ys, cat_mask, words=words if chosen == "words" else None)

    bolt_show = ys["show"].astype(bool)
    table = settle_table(cv["p_show"], bolt_show, cv["status_pred"], ys["status"], cv["kind_pred"], ys["kind"])
    res = next(r for r in results if r["name"] == chosen)
    speed = speed_test(con, rows, feat, model, n=min(1000, len(rows)))
    cal_info = None
    if calibration:
        cal_rows = load_rows(con, [v["name"] for v in calibration.values()])
        cal = [cal_rows[k] for k in calibration if k in cal_rows]
        cX = feat.matrix(cal, [_as_utc(calibration[r["full_name"].lower()]["t"]) for r in cal])
        cE, _, _ = embed_cached([embed_text(r) for r in cal], lambda: Embedder("cpu"))
        cp = show_prob(model, model.predict_proba(cX, cE, [word_text(r) for r in cal]))
        cy = np.array([calibration[r["full_name"].lower()]["status"] in SHOW for r in cal])
        c5, ct5 = (share_at_leak_sure(cp, cy, 0.05, args.line_sure) if args.line_sure
                   else share_at_leak(cp, cy, 0.05))
        c98, ct98, _ = share_at_agreement(cp, cy, 0.98)
        c99, ct99, _ = share_at_agreement(cp, cy, 0.99)
        cal_info = {"repos": len(cal), "hides": int((~cy).sum()), "share_leak5": c5, "t_leak5": ct5,
                    "line_sure": args.line_sure or None,
                    "t98": ct98, "t99": ct99, "cv_t_leak5": res["t_leak5"]}
        say(f"safe line set on the {len(cal)} calibration repos ({cal_info['hides']} hides"
            f"{f', {args.line_sure:.0%} sure of at most 5%' if args.line_sure else ''}): "
            f"{ct5:.4f} (cross validation said {res['t_leak5']:.4f}); decides {c5:.1%} of them")

    bundle = {
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "variant": chosen, "seed": args.seed, "model": model, "languages": feat.languages,
        "fact_names": feat.names, "train_repos": sorted(r["full_name"].lower() for r in rows),
        "benchmark": sorted(bench),
        "t98": cal_info["t98"] if cal_info else res["t98"], "t99": cal_info["t99"] if cal_info else res["t99"],
        "t_leak5": cal_info["t_leak5"] if cal_info else res["t_leak5"],
        "calibration": sorted(calibration), "calibration_info": cal_info,
        "cv_summary": results, "with_db_verdicts": bool(args.with_db_verdicts),
        "holdout": sorted(holdout), "max_db_verdicts": args.max_db_verdicts,
        "embed_model": EMBED_MODEL, "target_model": BOLT,
    }
    # Write beside the old model and swap, so a shutdown in the middle leaves the old model whole.
    tmp = model_file.with_name(model_file.name + ".tmp")
    joblib.dump(bundle, tmp, compress=3)
    tmp.replace(model_file)
    oof = out_dir / "cv_predictions.jsonl"
    with open(oof, "w", encoding="utf-8") as f:
        for r, l, p, sp, kp in zip(rows, lbls, cv["p_show"], cv["status_pred"], cv["kind_pred"]):
            f.write(json.dumps({"repo": r["full_name"], "p_show": round(float(p), 5), "status_pred": sp,
                                "kind_pred": kp, "bolt_status": l["status"], "bolt_kind": l["kind"],
                                "bolt_show_votes": round(l["show_votes"], 4)}) + "\n")

    days = X[:, feat.names.index("days_push")]
    report = render_train_report(info, ceiling, ys, results, chosen, table, res, speed, cv, lbls, feat, model,
                                 time.perf_counter() - t_start, days)
    if "gemini" in args.judge:
        # The report was written for Bolt's labels; name the judge the labels really came from.
        report = report.replace(f"{BOLT} (Bolt)", "gemini-decision-2 (Gemini Decision 2)").replace("Bolt", "Gemini")
    (out_dir / "report.txt").write_text(report, encoding="utf-8")
    say(report)
    say(f"\nsaved {model_file}\nsaved {out_dir / 'report.txt'}\nsaved {oof}")


def _hide_breakdown(cv, ys, t: float) -> str:
    conf = np.maximum(cv["p_show"], 1 - cv["p_show"])
    s = conf >= t
    pred_show = cv["p_show"] >= 0.5
    out = []
    for st in STATUSES:
        m = ys["status"] == st
        if not m.any():
            continue
        out.append(f"  {st:<10} {int(m.sum()):>5} repos: settled {int((m & s).sum()):>5}, settled as show "
                   f"{int((m & s & pred_show).sum()):>5}, settled as hide {int((m & s & ~pred_show).sum()):>4}, "
                   f"left for the Archivist {int((m & ~s).sum()):>5}")
    return "\n".join(out)


def render_train_report(info, ceiling, ys, results, chosen, table, res, speed, cv, lbls, feat, model, seconds,
                        days) -> str:
    n = len(ys["show"])
    bolt_show = ys["show"].astype(bool)
    base = float(bolt_show.mean())
    hides = int((~bolt_show).sum())
    status_counts = collections.Counter(ys["status"])
    kind_counts = collections.Counter(ys["kind"])
    flaky = sum(1 for l in lbls if 0 < l["show_votes"] < 1)
    L = []
    w = L.append
    w("TRIAL LOCAL CLASSIFIER: CAN A SMALL MODEL SETTLE REPOS BEFORE THE ARCHIVIST?")
    w(f"Written {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC. Testing only; nothing here is used in production.")
    w("")
    src = np.array([l["source"] for l in lbls])
    w("DATA")
    w(f"  Target: {BOLT} (Bolt). Labels from two places:")
    w(f"    the day 1 speed test, majority of about 70 answers per repo: {int((src == 'answers').sum())} repos used;")
    w(f"    Bolt's single saved verdicts in the database from the live run (repos not in the speed test): "
      f"{int((src == 'db').sum())} used, {info['db_held']} of them held for a person (raw verdict read from last_error)"
      + ("" if info["db_verdicts"] else " (not asked for: train --with-db-verdicts)") + ".")
    w(f"  Labelled repos: {info['labelled']}. Benchmark repos removed: {info['excluded_benchmark']}. "
      f"No longer in the database: {info['missing_from_db']}. Used: {n}.")
    w("  Last push, by band: " + "; ".join(
        f"{name} {int(((days >= lo) & (days < hi)).sum())}" for name, lo, hi in PUSH_BANDS) +
      f"; unknown {int(np.isnan(days).sum())}.")
    w("  The speed test only had repos pushed in the days before it ran, so on its own it teaches nothing about")
    w("  stale repos. The database verdicts cover every push age.")
    w(f"  Bolt says show for {int(bolt_show.sum())} ({pct(base)}) and hide for {hides} ({pct(1 - base)}).")
    w("  Status: " + ", ".join(f"{k} {v}" for k, v in status_counts.most_common()))
    w("  Kind:   " + ", ".join(f"{k} {v}" for k, v in kind_counts.most_common()) +
      f"  (kinds with fewer than {MIN_KIND} repos, or outside the prompt's five, are folded into project when"
      " Bolt shows the repo and personal_or_site when it hides it)")
    w(f"  Repos where Bolt's own answers split on show/hide: {flaky} of {n}.")
    w("")
    w("THE BASELINE TO BEAT")
    w(f"  \"Always show\" agrees with Bolt on {pct(base, 2)} of these repos, settles 100% and catches 0 of {hides} hides.")
    w("  Every agreement number below must be read against that; the hide rows are the real test.")
    w("")
    w("THE CEILING")
    if not ceiling:
        w("  Not measured: trained on single saved verdicts, one answer per repo.")
    else:
      w(f"  Bolt against itself ({ceiling['answers']} usable answers on {ceiling['repos']} repos):")
      w(f"    same show/hide on every answer for {pct(ceiling['unanimous_side'], 1)} of repos;")
      w(f"    one answer matches the repo's own majority on show/hide {pct(ceiling['answer_side_match'], 2)}, "
        f"on status {pct(ceiling['answer_status_match'], 1)}, on kind {pct(ceiling['answer_kind_match'], 1)}.")
      w("  A copy of Bolt cannot be expected to agree with Bolt more than Bolt agrees with itself.")
    w("")
    w("MODEL")
    w("  Facts: the evidence the Archivist prompt shows, as numbers (stars, forks, size, days since push, creation")
    w("  and last release, commits, issues, PRs, releases, licence, topics, README length and link ratio, file tree")
    w("  counts and markers, manifests and dependency count, recent issues, language, archived, fork, homepage),")
    w("  plus the kind rule (utils/repo_kind.py) and the heuristic (utils/heuristic_filter.py) as categories.")
    w(f"  {len(feat.names)} fact columns. Text: all-MiniLM-L6-v2 embedding of the project's embedding text")
    w("  (embeddings/text.py compose_embedding_text) WITHOUT the summary field, which the Archivist writes itself.")
    w("  Variants (5-fold stratified cross validation by repo, out-of-fold predictions):")
    for r in results:
        w(f"    {r['name']:<6} AUC {r['auc']:.3f}  Brier {r['brier']:.4f}  accuracy at 0.5 {pct(r['acc'], 2)}  "
          f"settled at 98% agreement {pct(r['share98'])} (t={r['t98']:.3f})  at 99% {pct(r['share99'])} (t={r['t99']:.3f})  "
          f"with at most 5% of hides leaking {pct(r['leak5'])} (t={r['t_leak5']:.3f})")
    w("    stack = facts + out-of-fold logistic regression probabilities from the embedding;")
    w("    raw = facts + 384 embedding numbers; facts = no text at all.")
    w(f"  Chosen: {chosen}. HistGradientBoosting in CalibratedClassifierCV (isotonic for show/hide, sigmoid for")
    w("  status and kind), scikit-learn only.")
    w("")
    w(f"SETTLE TABLE (variant {chosen}, out-of-fold, {n} repos, {hides} Bolt hides)")
    w(format_table(table))
    w("")
    w(TABLE_KEY)
    w("")
    w("HEADLINE")
    w(f"  At >= 98% agreement with Bolt the classifier settles {pct(res['share98'])} of repos (threshold "
      f"{res['t98']:.3f}); at >= 99% it settles {pct(res['share99'])} (threshold {res['t99']:.3f}).")
    w(f"  For comparison, \"always show\" settles 100% at {pct(base, 2)}, and cannot reach 98% on any share.")
    w("  Read those with care: with 96% show, an agreement target is met mostly by the easy shows, and the 98% cut")
    w("  still waves many hides through as show. The cut that matters is how much can be settled while few Bolt")
    w(f"  hides slip through unread: at most 5% of hides leaking, {pct(res['leak5'])} settled (t={res['t_leak5']:.3f}); "
      f"at most 2%, {pct(res['leak2'])} (t={res['t_leak2']:.3f}).")
    cuts = [("98% cut", res["t98"]), ("99% cut", res["t99"]), ("5% leak cut", res["t_leak5"])]
    w("")
    w("  By last push (out of fold):")
    w(band_table(cv["p_show"], bolt_show, days, cuts))
    if len(set(src)) > 1:
        w("  By label source (out of fold):")
        for s_name, label in (("answers", "speed test majority"), ("db", "database single verdict")):
            m = src == s_name
            w(f"    {label}: {int(m.sum())} repos, {int((~bolt_show[m]).sum())} hides")
            for cname, t in cuts:
                r = settle_table(cv["p_show"][m], bolt_show[m], thresholds=[t])[0]
                w(f"      {cname:<12} settled {pct(r['share'])}, agreement {pct(r['agree'], 2)} (always show "
                  f"{pct(r['always_show_on_settled'], 2)}), hides as hide {r['settled_hide_bolt_agrees']}, "
                  f"as show {r['bolt_hide_settled_show']}, left {r['to_judge_bolt_hide']}")
    w("")
    for tgt_name, t in (("98%", res["t98"]), ("99%", res["t99"]), ("5% leak", res["t_leak5"])):
        row = settle_table(cv["p_show"], bolt_show, cv["status_pred"], ys["status"], cv["kind_pred"], ys["kind"],
                           thresholds=[t])[0]
        w(f"  At the {tgt_name} cut: settled {row['settled']} repos, agreement {pct(row['agree'], 2)} "
          f"(always show on the same repos: {pct(row['always_show_on_settled'], 2)}).")
        w(f"    Hides: of {hides} Bolt hides, {row['settled_hide_bolt_agrees']} settled correctly as hide, "
          f"{row['bolt_hide_settled_show']} settled wrongly as show, {row['to_judge_bolt_hide']} left for the Archivist.")
        w(f"    Settled as hide: {row['settled_hide']} ({row['settled_hide_bolt_agrees']} of them Bolt hides too).")
        w(f"    Status accuracy on settled {pct(row.get('status_acc'))} (always MAINTAINED {pct(row.get('status_base'))}); "
          f"kind accuracy {pct(row.get('kind_acc'))} (always project {pct(row.get('kind_base'))}).")
        w(f"    Where each Bolt status went at this cut:")
        w(_hide_breakdown(cv, ys, t))
    w("")
    w("SPEED (CPU, one process)")
    w(f"  torch {speed['torch']}, CUDA available: {speed['cuda']}, torch threads {speed['threads']}, sample {speed['n']} repos.")
    w(f"  Reading rows from SQLite:        {speed['db_read_rps']:,.0f} repos/s")
    w(f"  Building the fact features:      {speed['facts_rps']:,.0f} repos/s")
    w(f"  Building the embedding text:     {speed['text_rps']:,.0f} repos/s")
    w(f"  Embedding on CPU (batch 64):     {speed['embed_cpu_rps']:,.1f} repos/s")
    if "embed_gpu_rps" in speed:
        w(f"  Embedding on GPU (batch 128):    {speed['embed_gpu_rps']:,.1f} repos/s")
    else:
        w("  Embedding on GPU: not measured. The installed torch is a CPU-only build (torch.cuda.is_available() is")
        w("  False), so the GPU cannot be used without installing a CUDA build of torch, which this trial does not do.")
    w(f"  Prediction, batch of {speed['n']}:      {speed['predict_rps']:,.0f} repos/s")
    w(f"  Prediction, one repo at a time:  {speed['predict_one_rps']:,.0f} repos/s")
    e2e = speed["end_to_end_cpu_rps"]
    w(f"  All steps in a row on CPU:       {e2e:,.1f} repos/s. The census needs about {CENSUS_RATE:.0f} repos/s: "
      f"{'it keeps up' if e2e >= CENSUS_RATE else 'it does NOT keep up'}.")
    w("")
    w("WHAT WORRIED ME")
    w(f"  1. The hide class is small ({hides} repos, of which only "
      f"{status_counts.get('ABANDONED', 0)} ABANDONED and {status_counts.get('DEAD', 0)} DEAD). Numbers on it move a")
    w("     lot with a handful of repos; treat hide counts as rough.")
    w("  2. Agreement is with Bolt, not with the truth. Bolt's own mistakes are copied faithfully; the 200 human")
    w("     labels of the benchmark are the only way to see the truth, and they were kept out on purpose.")
    w("  3. The labels are Bolt's raw answers. Production then holds a show verdict for a person whenever the kind")
    w("     rule fires; the classifier sees the kind rule as a feature, so the two will often agree, but the test")
    w("     command reads held rows from last_error so that the comparison stays like for like.")
    w("  4. Evidence in the database may have been refreshed after Bolt answered. Ages are measured from the time")
    w("     of Bolt's answers, but counts (stars, commits) are today's.")
    w("  5. The sample is 10 to 5,000 star repos from the sampler, mostly real projects. New repos from a different")
    w("     source (for example a census of everything) will have far more junk, and the threshold found here may")
    w("     not hold there. Run the test command on them before trusting any cut.")
    w("  6. A model trained on the speed test alone (every repo pushed within days) looked excellent in cross")
    w("     validation and then did WORSE than always show on 1,020 unseen stratified repos (95.4% against 96.2%,")
    w("     26 of 39 hides settled as show at its 98% cut): it had never seen a stale repo, and ABANDONED was almost")
    w("     absent. Cross validation only speaks for repos like the ones it was trained on. That run is kept in")
    w("     report_speedtest_only.txt and test_report_speedtest_only.txt.")
    w("  7. Speeds were measured while the live classify run was using the same CPU, so they are on the low side.")
    w("")
    w(f"Run time {seconds / 60:.1f} minutes.")
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------------------
# predict and test
# ---------------------------------------------------------------------------

def load_bundle(path: str | Path | None = None) -> dict:
    import joblib

    path = Path(path) if path else MODEL_FILE
    if not path.exists():
        raise SystemExit(f"no model at {path}; run the train command first")
    return joblib.load(path)


def _as_utc(value) -> datetime | None:
    """A time from the database (stored as UTC, with or without the offset) or from the command line."""
    if not value:
        return None
    d = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def read_names(path: str) -> list[str]:
    names = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            names.append(line.removeprefix("https://github.com/").strip("/"))
    return list(dict.fromkeys(names))


def predict_rows(bundle: dict, rows: list[dict]) -> list[dict]:
    model: TrialModel = bundle["model"]
    feat = Featurizer(bundle["languages"])
    feat.names = bundle["fact_names"]
    now = datetime.now(timezone.utc)
    X = feat.matrix(rows, [now] * len(rows))
    E, _, _ = embed_cached([embed_text(r) for r in rows], lambda: Embedder("cpu"))
    pr = model.predict_proba(X, E, [word_text(r) for r in rows] if model.variant == "words" else None)
    p = show_prob(model, pr)
    days = X[:, feat.names.index("days_push")]
    t_leak = bundle.get("t_leak5", 1.0)
    out = []
    for i, r in enumerate(rows):
        st = {c: round(float(v), 4) for c, v in zip(model.classes["status"], pr["status"][i])}
        kd = {c: round(float(v), 4) for c, v in zip(model.classes["kind"], pr["kind"][i])}
        conf = max(p[i], 1 - p[i])
        out.append({
            "repo": r["full_name"], "p_show": round(float(p[i]), 5), "verdict": "show" if p[i] >= 0.5 else "hide",
            "confidence": round(float(conf), 5),
            "days_since_push": None if math.isnan(days[i]) else round(float(days[i]), 1),
            "settled_at_98": bool(conf >= bundle["t98"]), "settled_at_99": bool(conf >= bundle["t99"]),
            "settled_at_leak5": bool(conf >= t_leak),
            "status": max(st, key=st.get), "status_probs": st, "kind": max(kd, key=kd.get), "kind_probs": kd,
        })
    return out


def _gather(bundle: dict, con, names: list[str]) -> tuple[list[dict], list[str], list[str]]:
    bench = set(bundle["benchmark"]) | benchmark_names()
    skipped = [n for n in names if n.lower() in bench]
    wanted = [n for n in names if n.lower() not in bench]
    rows = load_rows(con, wanted)
    found = [rows[n.lower()] for n in wanted if n.lower() in rows]
    missing = [n for n in wanted if n.lower() not in rows]
    return found, missing, skipped


def cmd_predict(args) -> None:
    bundle = load_bundle()
    con = connect_ro(Path(args.db))
    names = read_names(args.repos)
    rows, missing, skipped = _gather(bundle, con, names)
    preds = predict_rows(bundle, rows) if rows else []
    out = Path(args.out) if args.out else OUT_DIR / "predictions.jsonl"
    _check_out(out)
    with open(out, "w", encoding="utf-8") as f:
        for p in preds:
            f.write(json.dumps(p) + "\n")
    say(f"{len(preds)} predicted, {len(missing)} not in the database, {len(skipped)} benchmark repos skipped")
    say(f"settled at the 98% cut: {sum(p['settled_at_98'] for p in preds)}; at the 99% cut: "
        f"{sum(p['settled_at_99'] for p in preds)}; at the 5% leak cut: {sum(p['settled_at_leak5'] for p in preds)}")
    say(f"wrote {out}")


_HELD = re.compile(r"held for a person: the model says (MAINTAINED|COMPLETE)")


GEMINI_ANSWERS = ROOT / "data" / "trial" / "gemini_judge" / "answers.jsonl"


def gemini_kinds(path: Path = GEMINI_ANSWERS) -> dict[str, str]:
    """{lower-case name: most likely kind} from Gemini Decision 2's saved answers (latest answer wins)."""
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            kp = r.get("kind_p") or {}
            if r.get("repo") and kp:
                out[r["repo"].lower()] = max(kp, key=kp.get)
    return out


def bolt_verdicts(con, judge: str) -> dict[str, dict]:
    """Bolt's saved verdict per repo (lower-case name): judged rows, plus rows held for a person.

    A held row has no status (UNKNOWN) and no classified_by; its last_error keeps what the model said,
    which is the raw answer the classifier was trained to copy.
    """
    out = {}
    like = f"%{judge}%"
    for r in query(con, "SELECT full_name, status, analyzed_at FROM repos WHERE classified_by LIKE ? "
                        "AND status != 'UNKNOWN' AND analyzed_at IS NOT NULL", (like,)):
        out[r["full_name"].lower()] = {"name": r["full_name"], "status": r["status"], "held": False,
                                       "t": r["analyzed_at"]}
    for r in query(con, "SELECT full_name, last_error, last_attempt_at FROM repos WHERE classified_by IS NULL "
                        "AND last_error LIKE ?", (f"%{judge}%held for a person%",)):
        m = _HELD.search(r["last_error"] or "")
        if m and r["full_name"].lower() not in out:
            out[r["full_name"].lower()] = {"name": r["full_name"], "status": m.group(1), "held": True,
                                           "t": r["last_attempt_at"]}
    return out


def _check_out(path: Path) -> None:
    if OUT_DIR.resolve() not in path.resolve().parents:
        raise SystemExit(f"outputs go under {OUT_DIR}")
    path.parent.mkdir(parents=True, exist_ok=True)


def cmd_test(args) -> None:
    bundle = load_bundle(args.model or None)
    con = connect_ro(Path(args.db))
    verdicts = bolt_verdicts(con, args.judge)
    if args.judged_before:
        # Replays an earlier round's exam: only verdicts Bolt had given by then.
        cut = _as_utc(args.judged_before)
        verdicts = {k: v for k, v in verdicts.items() if v["t"] and _as_utc(v["t"]) < cut}
    # The calibration repos set the model's safe line, so they are not a fair exam either.
    trained = set(bundle["train_repos"]) | set(bundle.get("calibration", []))
    for other in args.also_skip:
        # Lets an older model sit the same exam as a newer one: leave out what either was trained on.
        o = load_bundle(other)
        trained |= set(o["train_repos"]) | set(o.get("calibration", []))
    if args.repos:
        names = read_names(args.repos)
    elif args.new:
        names = [r["full_name"] for r in query(con, "SELECT full_name FROM repos ORDER BY id")
                 if r["full_name"].lower() in verdicts]
    else:
        raise SystemExit("give --repos FILE or --new")
    overlap = [n for n in names if n.lower() in trained]
    if not args.include_trained:
        names = [n for n in names if n.lower() not in trained]
    if not args.include_held:
        names = [n for n in names if not verdicts.get(n.lower(), {}).get("held")]
    rows, missing, skipped = _gather(bundle, con, names)
    judged = [r for r in rows if r["full_name"].lower() in verdicts]
    unjudged = len(rows) - len(judged)
    say(f"{len(names)} repos asked; trained on {len(overlap)} of them "
        f"({'kept' if args.include_trained else 'left out'}); {len(missing)} not in the database; "
        f"{len(skipped)} benchmark repos skipped; {unjudged} without a Bolt verdict yet; {len(judged)} to compare")
    if not judged:
        say("nothing to compare yet")
        return
    preds = predict_rows(bundle, judged)
    truth = [verdicts[r["full_name"].lower()] for r in judged]
    bolt_show = np.array([v["status"] in SHOW for v in truth])
    p = np.array([x["p_show"] for x in preds])
    st_true = np.array([v["status"] for v in truth], dtype=object)
    st_pred = np.array([x["status"] for x in preds], dtype=object)
    table = settle_table(p, bolt_show, st_pred, st_true, None, None)
    s98, t98, _ = share_at_agreement(p, bolt_show, 0.98)
    s99, t99, _ = share_at_agreement(p, bolt_show, 0.99)
    cut_list = [("98% cut", bundle["t98"]), ("99% cut", bundle["t99"]), ("5% leak cut", bundle.get("t_leak5", 1.0))]
    fixed = settle_table(p, bolt_show, st_pred, st_true, thresholds=[t for _, t in cut_list])
    hl5, htl5 = share_at_leak(p, bolt_show, 0.05)
    days = np.array([np.nan if x["days_since_push"] is None else x["days_since_push"] for x in preds], dtype=float)
    base = float(bolt_show.mean())
    held = sum(v["held"] for v in truth)
    L = [f"TEST OF THE TRIAL CLASSIFIER AGAINST BOLT'S SAVED VERDICTS ({datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC)",
         f"Model trained {bundle['created']}, variant {bundle['variant']}. Judge filter: classified_by LIKE '%{args.judge}%'.",
         f"Compared: {len(judged)} repos ({held} of them held for a person, verdict read from last_error). "
         f"Repos the model was trained on: {'kept' if args.include_trained else 'left out'} ({len(overlap)} asked).",
         f"Bolt shows {int(bolt_show.sum())} ({pct(base, 2)}), hides {int((~bolt_show).sum())}. "
         f"\"Always show\" agrees {pct(base, 2)}.",
         "",
         "Cuts fixed at training time (the honest test: chosen before seeing these repos):"]
    for (name, _), r in zip(cut_list, fixed):
        L.append(f"  {name} t={r['t']:.3f}: settled {r['settled']} ({pct(r['share'])}), agreement {pct(r['agree'], 2)} "
                 f"(always show on the same repos {pct(r['always_show_on_settled'], 2)}); settled as hide "
                 f"{r['settled_hide']} ({r['settled_hide_bolt_agrees']} Bolt agrees); Bolt hides settled as show "
                 f"{r['bolt_hide_settled_show']} of {r['bolt_hide_total']}.")
    L += ["",
          f"Hindsight (cut chosen on these repos, optimistic): 98% agreement at {pct(s98)} settled (t={t98:.3f}); "
          f"99% at {pct(s99)} (t={t99:.3f}); at most 5% of hides leaking at {pct(hl5)} (t={htl5:.3f}).",
          "", "By last push, at the fixed cuts:", band_table(p, bolt_show, days, cut_list),
          "", format_table(table), "", TABLE_KEY.replace("status/kind", "status     ").replace(
              "top-class accuracy on the settled repos against Bolt's majority status / kind",
              "top-class status accuracy on the settled repos against Bolt's saved status (kind is not saved)"), ""]
    L.append("Bolt's verdicts here are single answers, not a majority of 70, so a little of the disagreement is Bolt's own noise.")
    text = "\n".join(L) + "\n"
    out = Path(args.out) if args.out else OUT_DIR / "test_report.txt"
    _check_out(out)
    out.write_text(text, encoding="utf-8")
    with open(out.with_suffix(".jsonl"), "w", encoding="utf-8") as f:
        for x, v in zip(preds, truth):
            f.write(json.dumps({**x, "bolt_status": v["status"], "bolt_held": v["held"]}) + "\n")
    say(text)
    say(f"wrote {out} and {out.with_suffix('.jsonl')}")


# ---------------------------------------------------------------------------
# selftest: no network, no database, no model download
# ---------------------------------------------------------------------------

def cmd_selftest(args) -> None:
    rng = np.random.default_rng(0)
    # settle table and share search on hand-made numbers
    p = np.array([0.99, 0.98, 0.9, 0.6, 0.4, 0.02])
    y = np.array([True, True, False, True, False, False])
    t = settle_table(p, y, thresholds=[0.95])[0]
    assert t["settled"] == 3 and t["settled_hide"] == 1 and t["settled_hide_bolt_agrees"] == 1, t
    assert t["bolt_hide_settled_show"] == 0 and abs(t["agree"] - 1.0) < 1e-9, t
    share, thr, k = share_at_agreement(p, y, 0.99)
    assert k == 3 and abs(thr - 0.98) < 1e-9, (share, thr, k)
    # 0.9 is a hide settled as show; allowing no leak means cutting above it
    ls, lt = share_at_leak(p, y, 0.0)
    assert abs(ls - 3 / 6) < 1e-9 and abs(lt - 0.98) < 1e-9, (ls, lt)
    # features on a fake row
    row = {c: None for c in COLUMNS}
    row.update(full_name="someone/awesome-things", description="A curated list of things", stars=40,
               readme="- [a](https://a.example)\n" * 30, file_tree="src/, README.md, package.json", topics='["list"]',
               pushed_at="2026-01-01 00:00:00", created_at="2020-01-01 00:00:00", archived=0)
    f = facts(row, datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert f["kind_rule"] == KIND_CODES["link_catalogue"], f["kind_rule"]
    assert f["tree_manifest"] == 1.0 and f["tree_src"] == 1.0 and math.isnan(f["forks"])
    assert 330 <= f["days_push"] <= 335
    assert "summary" not in embed_text({**row, "summary": "LEAK"}) and "LEAK" not in embed_text({**row, "summary": "LEAK"})
    # a tiny model on synthetic data
    n = 400
    feat = Featurizer(["Python"])
    rows = []
    for i in range(n):
        r = dict(row, full_name=f"o/r{i}", stars=int(rng.integers(10, 5000)), language="Python",
                 readme=("real software " * int(rng.integers(1, 200))), description=f"thing {i}")
        rows.append(r)
    X = feat.matrix(rows, [datetime(2026, 12, 1, tzinfo=timezone.utc)] * n)
    emb = rng.standard_normal((n, 16)).astype(np.float32)
    show = (X[:, feat.names.index("stars")] > 5).astype(int)
    status = np.where(show == 1, np.where(rng.random(n) < 0.8, "MAINTAINED", "COMPLETE"), "GENERATED")
    kind = np.where(show == 1, "project", "catalogue")
    kind[::3] = NO_KIND  # a third of the rows carry no kind, like database verdicts
    m = TrialModel("stack").fit(X, emb, {"show": show, "status": status, "kind": kind, "kind_mask": kind != NO_KIND},
                                feat.categorical_mask())
    assert NO_KIND not in m.classes["kind"], m.classes["kind"]
    pr = m.predict_proba(X, emb)
    acc = ((show_prob(m, pr) >= 0.5) == show.astype(bool)).mean()
    assert acc > 0.9, acc
    # the words variant: a hidden repo's README says so in plain words, which only the word reader can see
    words = [("profile readme about me" if not s else "a small tool you can install") + f" w{i % 7}"
             for i, s in enumerate(show)]
    wm = TrialModel("words").fit(X, emb, {"show": show, "status": status, "kind": kind, "kind_mask": kind != NO_KIND},
                                 feat.categorical_mask(), words=words)
    wacc = ((show_prob(wm, wm.predict_proba(X, emb, words)) >= 0.5) == show.astype(bool)).mean()
    assert wacc > 0.9, wacc
    assert word_text({"full_name": "me/me", "readme": "Hi, I am me", "file_tree": "src/, README.md"}).startswith("me me")
    say(f"selftest passed (synthetic accuracy {acc:.3f}, with words {wacc:.3f})")


# ---------------------------------------------------------------------------

def main(argv=None) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default=str(DB_PATH), help="SQLite file, opened read only")
    sub = ap.add_subparsers(dest="cmd", required=True)
    tr = sub.add_parser("train", help="fit on Bolt's labels, cross validate, save the model and report.txt")
    tr.add_argument("--answers", default=str(ANSWERS), help='"none" to train on database verdicts only')
    tr.add_argument("--variants", default="stack,facts",
                    help="variants to cross validate (raw is also available; it is slow and was not better)")
    tr.add_argument("--variant", default="", help="force the saved variant (default: most settled at the 5%% leak cut)")
    tr.add_argument("--with-db-verdicts", action="store_true",
                    help="also train on Bolt's single verdicts saved in the database (covers stale repos)")
    tr.add_argument("--judge", default="bolt", help="substring of classified_by that marks the judge")
    tr.add_argument("--seed", type=int, default=7)
    tr.add_argument("--holdout", default="", metavar="FILE",
                    help="repos never to train on (one full_name per line): the fixed exam")
    tr.add_argument("--max-db-verdicts", type=int, default=None, metavar="N",
                    help="train on only the earliest N saved database verdicts (with --with-db-verdicts)")
    tr.add_argument("--calibrate-file", default="", metavar="FILE",
                    help="set the safe lines on these repos (one owner/name a line), kept out of training")
    tr.add_argument("--line-sure", type=float, default=0.0, metavar="P",
                    help="with --calibrate(-file): put the 5%% leak line where we are P sure (e.g. 0.9) it holds")
    tr.add_argument("--calibrate", type=int, default=0, metavar="N",
                    help="set the safe lines on the N newest census verdicts, kept out of training")
    tr.add_argument("--out-dir", default="", metavar="DIR",
                    help="write the model and reports here instead of data/trial/classifier (must be under it)")
    pp = sub.add_parser("predict", help="predict repos listed in a file (one full_name per line)")
    pp.add_argument("--repos", required=True)
    pp.add_argument("--out", default="")
    te = sub.add_parser("test", help="predict repos and compare with the verdict Bolt saved in the database")
    te.add_argument("--repos", default="")
    te.add_argument("--new", action="store_true", help="every repo with a saved Bolt verdict")
    te.add_argument("--judge", default="bolt", help="substring of classified_by that marks the judge")
    te.add_argument("--include-trained", action="store_true", help="keep repos the model was trained on")
    te.add_argument("--no-held", dest="include_held", action="store_false",
                    help="leave out rows held for a person (verdict read from last_error)")
    te.add_argument("--model", default="", help="a saved model to test instead of model.joblib")
    te.add_argument("--also-skip", action="append", default=[], metavar="MODEL",
                    help="also leave out repos this other saved model was trained on (repeatable)")
    te.add_argument("--judged-before", default="", metavar="UTC",
                    help="only count Bolt verdicts given before this time, e.g. 2026-12-07T07:30:00+00:00")
    te.add_argument("--out", default="")
    sub.add_parser("selftest", help="small checks, no database and no network")
    args = ap.parse_args(argv)
    {"train": cmd_train, "predict": cmd_predict, "test": cmd_test, "selftest": cmd_selftest}[args.cmd](args)


if __name__ == "__main__":
    main()
