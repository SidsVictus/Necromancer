"""Benchmark the production Archivist against the owner's hand labels.

Inputs are the snapshotted draw (``data/benchmark_draw_200.json``) and the labels
imported from the form (``tests/fixtures/benchmark_labels.json``). The model sees
the same snapshot the owner labelled; nothing is re-fetched and no prediction is
cached.

Headline: INELIGIBLE precision and recall with 95% Wilson intervals, because
always answering ELIGIBLE already scores high accuracy on this corpus. That
always-ELIGIBLE baseline is printed beside every number. A failed call (timeout,
error, unparseable answer) is counted as the wrong answer and listed separately.

Run it through the CLI: ``necromancer benchmark run --provider nim``.
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import inspect
import json
import math
import re
import time
from datetime import UTC, datetime
from pathlib import Path

from necromancer.scripts.draw_benchmark_set import (
    AGE_BANDS,
    BASE_PATH,
    DRAW_PATH,
    LABELS,
    group_of,
)

LABELS_PATH = Path("tests/fixtures/benchmark_labels.json")
OUT_DIR = Path("benchmark_results")

ELIGIBLE = {"COMPLETE", "MAINTAINED"}
INELIGIBLE = {"ABANDONED", "DEAD", "GENERATED"}
FAIL = "FAIL"

READY_MIN_INELIGIBLE = 20   # fewer than this and the recall interval is too wide to mean much


class BenchmarkError(Exception):
    """A problem the person running the command can fix; the message says how."""


def group_key(name: str) -> tuple:
    """Order groups as jar first, then stale from youngest band to oldest."""
    bands = ["under 6m"] + [b[0] for b in AGE_BANDS] + ["8y+", "unknown"]
    if name == "jar":
        return (0, 0, name)
    band = name.removeprefix("stale ")
    return (1, bands.index(band) if band in bands else len(bands), name)


def to_binary(label: str | None) -> str:
    if label in ELIGIBLE:
        return "ELIGIBLE"
    if label in INELIGIBLE:
        return "INELIGIBLE"
    return FAIL


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """95% Wilson score interval for k successes out of n. None when n is 0."""
    if n <= 0:
        return None
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


# --------------------------------------------------------------------------
# Files
# --------------------------------------------------------------------------

def load_draw(path: Path = DRAW_PATH) -> dict:
    """The grown draw, or the original 60 wrapped in the same shape if the
    grown draw has not been made yet."""
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    if path == DRAW_PATH and BASE_PATH.exists():
        from necromancer.scripts.draw_benchmark_set import load_base, new_draw

        return new_draw(load_base(BASE_PATH))
    raise BenchmarkError(f"No draw at {path}. Run `necromancer benchmark draw` first.")


def load_labels(path: Path = LABELS_PATH) -> dict | None:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def label_map(labels: dict | None) -> dict[str, dict]:
    if not labels:
        return {}
    return {x["full_name"]: x for x in labels.get("labels", []) if x.get("label") in LABELS}


def _check_pair(draw: dict, labels: dict) -> None:
    """Test data and real data must never be mixed."""
    if bool(draw.get("test_data")) != bool(labels.get("test_data")):
        raise BenchmarkError(
            "One of the draw and the labels file is marked as test data and the other is not. "
            "Refusing to mix made-up labels with real repos.")


# --------------------------------------------------------------------------
# Status and label import
# --------------------------------------------------------------------------

def label_status(draw: dict, labels: dict | None) -> dict:
    lm = label_map(labels)
    names = {r["full_name"] for r in draw["rows"]}
    groups: dict[str, dict] = {}
    for r in sorted(draw["rows"], key=lambda r: r["n"]):
        g = groups.setdefault(r.get("group") or group_of(r), {"rows": 0, "labelled": 0, "ineligible": 0})
        g["rows"] += 1
        if r["full_name"] in lm:
            g["labelled"] += 1
            g["ineligible"] += int(lm[r["full_name"]]["label"] in INELIGIBLE)
    labelled = sum(g["labelled"] for g in groups.values())
    inel = sum(g["ineligible"] for g in groups.values())
    empty = len([s for s in draw.get("slots", []) if not s.get("filled")])
    skipped = len([x for x in (labels or {}).get("labels", []) if x.get("skipped") and x.get("label") not in LABELS])
    reasons = []
    if empty:
        reasons.append(f"{empty} of {draw.get('planned', len(draw['rows']))} slots are not drawn yet")
    if labelled < len(draw["rows"]):
        reasons.append(f"{len(draw['rows']) - labelled} drawn repos have no label")
    if inel < READY_MIN_INELIGIBLE:
        reasons.append(f"only {inel} INELIGIBLE labels (want at least {READY_MIN_INELIGIBLE})")
    return {
        "drawn": len(draw["rows"]),
        "planned": draw.get("planned", len(draw["rows"])),
        "empty_slots": empty,
        "labelled": labelled,
        "skipped": skipped,
        "ineligible": inel,
        "by_group": {g: groups[g] for g in sorted(groups, key=group_key)},
        "unknown_labels": sorted(set(lm) - names),
        "ready": not reasons,
        "not_ready_because": reasons,
        "labels_imported_at": (labels or {}).get("imported_at"),
    }


def import_labels(export_path: Path, draw: dict, out_path: Path = LABELS_PATH,
                  force: bool = False, draw_path: Path = DRAW_PATH) -> dict:
    """Turn a form export into the labels file. Refuses to change or drop an
    existing label unless ``force`` is set."""
    raw = export_path.read_bytes()
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BenchmarkError(f"{export_path} is not a JSON file ({exc}).") from exc
    items = data if isinstance(data, list) else (data.get("labels") if isinstance(data, dict) else None)
    if not isinstance(items, list):
        raise BenchmarkError(f"{export_path} is not a label export from the form.")
    by_name = {r["full_name"]: r for r in draw["rows"]}
    labels, unknown, bad = [], [], []
    for x in items:
        if not isinstance(x, dict) or not isinstance(x.get("full_name"), str):
            continue
        label = x.get("expected", x.get("label"))
        note = x.get("reason", x.get("note")) or ""
        if label in (None, ""):
            if x.get("skipped") and x["full_name"] in by_name:
                labels.append({"n": by_name[x["full_name"]]["n"], "full_name": x["full_name"],
                               "label": None, "skipped": True, "note": note})
            continue
        if label not in LABELS:
            bad.append(f"{x['full_name']}: {label!r}")
            continue
        row = by_name.get(x["full_name"])
        if row is None:
            unknown.append(x["full_name"])
            continue
        labels.append({"n": row["n"], "full_name": row["full_name"], "label": label, "note": note,
                       "group": row.get("group") or group_of(row), "stratum": row.get("stratum")})
    if bad:
        raise BenchmarkError("Unknown labels in the export: " + "; ".join(bad[:10]))
    labels.sort(key=lambda x: x["n"])

    old = label_map(load_labels(out_path))
    new = {x["full_name"]: x for x in labels if x.get("label")}
    changed = sorted(n for n in old if n in new and old[n]["label"] != new[n]["label"])
    dropped = sorted(n for n in old if n not in new)
    added = sorted(n for n in new if n not in old)
    if (changed or dropped) and not force:
        raise BenchmarkError(
            f"This export would change {len(changed)} and drop {len(dropped)} labels already in "
            f"{out_path} (for example: {', '.join((changed + dropped)[:5])}). "
            "If the export is the newer one, run again with --replace.")

    out = {
        "what": ("The owner's hand labels for the Necromancer benchmark: the ground truth. "
                 "Made in tests/fixtures/eval_labeling_form.html and imported with "
                 "`necromancer benchmark import-labels`. Do not edit by hand."),
        "test_data": bool(draw.get("test_data")),
        "draw_file": str(draw_path).replace("\\", "/"),
        "draw_seed": draw.get("seed"),
        "base_seed": draw.get("base_seed"),
        "imported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "source_file": export_path.name,
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "exported_at": data.get("exported_at") if isinstance(data, dict) else None,
        "count": len(new),
        "labels": labels,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    return {"labelled": len(new), "added": len(added), "changed": len(changed),
            "dropped": len(dropped), "unknown": unknown, "path": str(out_path)}


# --------------------------------------------------------------------------
# Running the Archivist
# --------------------------------------------------------------------------

def _dt(value):
    """Snapshot dates are strings in a few formats; the Archivist wants datetimes."""
    if not value:
        return None
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is not None:
        d = d.astimezone(UTC).replace(tzinfo=None)
    return d


def repo_from_row(row: dict):
    """A detached Repo built from one snapshot row (never added to a session)."""
    from necromancer.db.models import Repo, RepoStatus

    fields = {
        "github_id": row.get("github_id") or 0,
        "full_name": row["full_name"],
        "description": row.get("description"),
        "stars": row.get("stars") or 0,
        "language": row.get("language"),
        "topics": json.dumps(row.get("topics") or []),
        "pushed_at": _dt(row.get("pushed_at")),
        "created_at": _dt(row.get("created_at")),
        "license": None if row.get("license") in (None, "none") else row.get("license"),
        "size_kb": row.get("size_kb"),
        "readme": row.get("readme"),
        "file_tree": row.get("file_tree"),
        "deps": row.get("deps"),
        "archived": bool(row.get("archived", False)),
        "status": RepoStatus.UNKNOWN,
        "source": "benchmark",
        "sample_stratum": (row.get("cell") or "")[:80] or None,
    }
    for name in ("forks", "open_issues", "closed_issues", "open_prs", "merged_prs",
                 "releases_count", "commits_last_year", "total_commits", "readme_path",
                 "is_fork", "homepage", "default_branch"):
        if row.get(name) is not None:
            fields[name] = row[name]
    if row.get("last_release_at"):
        fields["last_release_at"] = _dt(row["last_release_at"])
    if row.get("recent_issues"):
        fields["recent_issues"] = json.dumps(row["recent_issues"])
    known = set(Repo.__table__.columns.keys())
    return Repo(**{k: v for k, v in fields.items() if k in known})


def failure_kind(status: str | None, reason: str | None) -> str | None:
    """None if the Archivist gave one of the five labels, else why it did not."""
    if status in LABELS:
        return None
    text = (reason or "").lower()
    if "timeout" in text or "timed out" in text:
        return "timeout"
    if any(w in text for w in ("pars", "json", "valueerror", "decode", "invalid")):
        return "unparseable"
    if any(w in text for w in ("fail", "error", "exception", "http", "429", "503")):
        return "error"
    return "unparseable"   # the model answered, but not with one of the five labels


async def _make_archivist(provider: str, model: str | None):
    from necromancer.agents import archivist as mod

    factory = mod.get_archivist
    params = inspect.signature(factory).parameters
    config_error = getattr(mod, "ProviderConfigError", None)
    try:
        arch = factory(provider, model=model) if "model" in params else factory(provider)
        if inspect.isawaitable(arch):
            arch = await arch
    except Exception as exc:
        if config_error is not None and isinstance(exc, config_error):
            raise BenchmarkError(f"The Archivist cannot start: {exc}") from exc
        raise
    prov = getattr(arch, "provider", None)
    if model and "model" not in params:
        if prov is None or not hasattr(prov, "model"):
            raise BenchmarkError("This Archivist cannot be told which model to use; drop --model.")
        prov.model = model
    return arch


def prompt_info() -> dict:
    """Prompt version as declared by the Archivist module, plus a hash of its text."""
    from necromancer.agents import archivist as mod

    version = getattr(mod, "PROMPT_VERSION", None)
    texts = [v for k, v in sorted(vars(mod).items()) if k.endswith("_PROMPT") and isinstance(v, str)]
    sha = hashlib.sha256("\n".join(texts).encode("utf-8")).hexdigest()[:12] if texts else None
    return {"prompt_version": version or (f"sha:{sha}" if sha else "unknown"), "prompt_sha": sha}


def draw_clock(row: dict) -> datetime | None:
    """The moment the row's evidence was captured, as an aware UTC datetime."""
    value = row.get("evidence_fetched_at") or row.get("drawn_at")
    if not value:
        return None
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def select_rows(draw: dict, labels: dict | None, limit: int | None = None) -> list[tuple[dict, str]]:
    lm = label_map(labels)
    pairs = [(r, lm[r["full_name"]]["label"]) for r in sorted(draw["rows"], key=lambda r: r["n"])
             if r["full_name"] in lm]
    return pairs[:limit] if limit else pairs


NO_LABELS_MESSAGE = (
    "No labels yet, so there is nothing to score. Open tests/fixtures/eval_labeling_form.html "
    "in a browser, label the repos, press 'Export labels (JSON)', then run "
    "`necromancer benchmark import-labels <the exported file>`.")


async def run_benchmark(provider: str, model: str | None = None, *, limit: int | None = None,
                        timeout: float = 300.0, pace: float = 0.0,
                        draw_path: Path = DRAW_PATH, labels_path: Path = LABELS_PATH,
                        out_dir: Path = OUT_DIR, archivist=None, echo=print,
                        freeze: bool = True) -> dict:
    draw = load_draw(draw_path)
    labels = load_labels(labels_path)
    if not labels or not label_map(labels):
        raise BenchmarkError(NO_LABELS_MESSAGE)
    _check_pair(draw, labels)
    pairs = select_rows(draw, labels, limit)
    if not pairs:
        raise BenchmarkError("None of the labelled repos are in the draw. Was the right draw file used?")

    arch = archivist or await _make_archivist(provider, model)
    used_model = getattr(getattr(arch, "provider", None), "model", None) or model
    original_fmt = getattr(arch, "_format_prompt", None)
    try:
        takes_now = original_fmt is not None and "now" in inspect.signature(original_fmt).parameters
    except (TypeError, ValueError):
        takes_now = False
    started = datetime.now(UTC)
    stamp = started.strftime("%Y%m%d_%H%M%S")
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", f"{provider}_{used_model or 'default'}")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"benchmark_{safe}_{stamp}.json"

    meta = {
        "what": "Necromancer Archivist benchmark run",
        "test_data": bool(draw.get("test_data")),
        "provider": provider,
        "model": used_model,
        **prompt_info(),
        "date": started.isoformat(timespec="seconds"),
        "draw_file": str(draw_path).replace("\\", "/"),
        "draw_seed": draw.get("seed"),
        "base_seed": draw.get("base_seed"),
        "labels_file": str(labels_path).replace("\\", "/"),
        "labels_sha256": hashlib.sha256(labels_path.read_bytes()).hexdigest(),
        "labels_imported_at": labels.get("imported_at"),
        "limit": limit,
        "timeout_s": timeout,
        "failures_count_as_wrong": True,
        "clock": "ages measured from each row's draw date" if freeze else "ages measured from today",
    }
    records: list[dict] = []

    def write(complete: bool) -> None:
        report = compute_report(records)
        out_path.write_text(json.dumps(
            {**meta, "complete": complete, "finished": datetime.now(UTC).isoformat(timespec="seconds"),
             "report": report, "rows": records}, indent=1, ensure_ascii=False), encoding="utf-8")

    try:
        for i, (row, expected) in enumerate(pairs, 1):
            repo = repo_from_row(row)
            clock_note = "live"
            if freeze and original_fmt is not None and takes_now:
                as_of = draw_clock(row)
                if as_of is not None:
                    # The prompt states ages ("pushed 400 days ago"). Measure them from the
                    # day the row was drawn, so the model reads what the owner read.
                    arch._format_prompt = functools.partial(original_fmt, now=as_of)
                    clock_note = as_of.date().isoformat()
            prompt_sha = None
            fmt = getattr(arch, "_format_prompt", None)
            if callable(fmt):
                try:
                    prompt_sha = hashlib.sha256(fmt(repo).encode("utf-8")).hexdigest()[:12]
                except Exception:
                    prompt_sha = None
            t0 = time.monotonic()
            predicted, reason, kind, detail = FAIL, "", None, ""
            answered_by = {}
            try:
                result = await asyncio.wait_for(arch.classify(repo), timeout=timeout)
                status = getattr(getattr(result, "status", None), "value", getattr(result, "status", None))
                reason = str(getattr(result, "reason", "") or "")
                problem = str(getattr(result, "problem", "") or "")
                kind = failure_kind(status, f"{problem} {reason}")
                if kind is None:
                    predicted = status
                else:
                    if getattr(result, "deferred", False):
                        kind = "error"
                    detail = f"Archivist returned {status}: {(problem or reason)[:200]}"
                answered_by = {"provider": getattr(result, "provider", None),
                               "model": getattr(result, "model", None),
                               "classified_by": getattr(result, "classified_by", None)}
            except asyncio.TimeoutError:
                kind, detail = "timeout", f"no answer within {timeout:.0f}s"
            except Exception as exc:  # a crash is a failed call, never a skipped row
                kind, detail = "error", f"{type(exc).__name__}: {str(exc)[:200]}"
            latency = round(time.monotonic() - t0, 2)
            exp_bin, pred_bin = to_binary(expected), to_binary(predicted)
            records.append({
                "n": row["n"], "full_name": row["full_name"], "group": row.get("group") or group_of(row),
                "stratum": row.get("stratum"), "language": row.get("language"),
                "expected": expected, "expected_binary": exp_bin,
                "predicted": predicted, "predicted_binary": pred_bin,
                "correct_binary": pred_bin == exp_bin, "correct_5way": predicted == expected,
                "failure": kind, "failure_detail": detail, "reason": reason[:500],
                "latency_s": latency, "prompt_sha": prompt_sha, "clock": clock_note, **answered_by,
            })
            mark = "ok" if pred_bin == exp_bin else ("FAIL " + kind if kind else "wrong")
            echo(f"[{i}/{len(pairs)}] #{row['n']} {row['full_name']}: expected {expected}, got {predicted} ({mark}, {latency}s)")
            write(False)
            if pace and i < len(pairs):
                await asyncio.sleep(pace)
    finally:
        if "_format_prompt" in getattr(arch, "__dict__", {}):
            del arch.__dict__["_format_prompt"]   # put the class method back
        if archivist is None and hasattr(arch, "close"):
            try:
                await arch.close()
            except Exception:
                pass
    write(True)
    models = sorted({r.get("model") for r in records if r.get("model")})
    if models and not meta["model"]:
        meta["model"] = ", ".join(models)
        write(True)
    return {"path": str(out_path), "meta": meta, "report": compute_report(records), "rows": records}


# --------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------

def _binary_counts(recs: list[dict]) -> dict:
    """INELIGIBLE is the positive class. A failure counts as the wrong side."""
    tp = fp = fn = tn = 0
    for r in recs:
        exp_inel = r["expected_binary"] == "INELIGIBLE"
        if r["predicted_binary"] == FAIL:
            said_inel = not exp_inel          # wrong whichever way
        else:
            said_inel = r["predicted_binary"] == "INELIGIBLE"
        if exp_inel and said_inel:
            tp += 1
        elif exp_inel:
            fn += 1
        elif said_inel:
            fp += 1
        else:
            tn += 1
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn}


def _ratio(k: int, n: int) -> dict:
    ci = wilson(k, n)
    return {"value": (k / n) if n else None, "k": k, "n": n, "ci95": list(ci) if ci else None}


def _metrics(recs: list[dict]) -> dict:
    c = _binary_counts(recs)
    n = len(recs)
    n_inel = c["tp"] + c["fn"]
    n_elig = n - n_inel
    precision = _ratio(c["tp"], c["tp"] + c["fp"])
    recall = _ratio(c["tp"], n_inel)
    p, r = precision["value"], recall["value"]
    f1 = (2 * p * r / (p + r)) if p and r else (0.0 if p is not None and r is not None else None)
    return {
        "n": n, "n_ineligible": n_inel, "n_eligible": n_elig,
        "counts": c,
        "ineligible_precision": precision,
        "ineligible_recall": recall,
        "ineligible_f1": f1,
        "binary_accuracy": _ratio(c["tp"] + c["tn"], n),
        "five_way_accuracy": _ratio(sum(1 for x in recs if x["correct_5way"]), n),
        "failures": sum(1 for x in recs if x["failure"]),
        "baseline_always_eligible": {
            "binary_accuracy": _ratio(n_elig, n),
            "ineligible_recall": _ratio(0, n_inel),
            "ineligible_precision": None,   # it never says INELIGIBLE
        },
    }


def compute_report(recs: list[dict]) -> dict:
    cols = LABELS + [FAIL]
    confusion = {e: {p: 0 for p in cols} for e in LABELS}
    for r in recs:
        confusion[r["expected"]][r["predicted"] if r["predicted"] in LABELS else FAIL] += 1
    groups: dict[str, list] = {}
    for r in recs:
        groups.setdefault(r["group"], []).append(r)
    failures = [
        {"n": r["n"], "full_name": r["full_name"], "kind": r["failure"], "detail": r["failure_detail"],
         "expected": r["expected"]}
        for r in recs if r["failure"]
    ]
    by_kind: dict[str, int] = {}
    for f in failures:
        by_kind[f["kind"]] = by_kind.get(f["kind"], 0) + 1
    return {
        "overall": _metrics(recs),
        "confusion_5way": {"rows": "expected", "columns": "predicted", "table": confusion},
        "by_group": {g: _metrics(groups[g]) for g in sorted(groups, key=group_key)},
        "failures": {"count": len(failures), "by_kind": by_kind, "list": failures},
        "note": ("The draw over-samples stale repos on purpose, so these numbers describe the "
                 "benchmark set, not the corpus. See by_group['jar'] for the corpus-like slice."),
    }


def _pct(r: dict | None) -> str:
    if not r or r.get("value") is None:
        return "n/a"
    lo, hi = r["ci95"]
    return f"{100 * r['value']:.1f}% [{100 * lo:.0f}-{100 * hi:.0f}] ({r['k']}/{r['n']})"


def format_report(result: dict) -> str:
    meta, rep = result["meta"], result["report"]
    o = rep["overall"]
    b = o["baseline_always_eligible"]
    lines = []
    if meta.get("test_data"):
        lines.append("*** TEST DATA: made-up repos and labels. These numbers mean nothing. ***")
    lines += [
        f"Archivist benchmark: {meta['provider']} / {meta['model'] or 'default model'}",
        f"prompt {meta['prompt_version']}, draw seed {meta['draw_seed']}, {meta['date']}",
        f"{o['n']} labelled repos ({o['n_ineligible']} INELIGIBLE, {o['n_eligible']} ELIGIBLE), "
        f"{o['failures']} failed calls counted as wrong",
        "",
        f"{'':28}{'model':>34}   {'always ELIGIBLE':>30}",
        f"{'INELIGIBLE precision':28}{_pct(o['ineligible_precision']):>34}   {'n/a (never says it)':>30}",
        f"{'INELIGIBLE recall':28}{_pct(o['ineligible_recall']):>34}   {_pct(b['ineligible_recall']):>30}",
        f"{'binary accuracy':28}{_pct(o['binary_accuracy']):>34}   {_pct(b['binary_accuracy']):>30}",
        f"{'5-way accuracy':28}{_pct(o['five_way_accuracy']):>34}",
        "",
        "Confusion (rows = owner's label, columns = Archivist):",
    ]
    cols = LABELS + [FAIL]
    lines.append(f"{'':12}" + "".join(f"{c[:10]:>11}" for c in cols))
    for e in LABELS:
        lines.append(f"{e:12}" + "".join(f"{rep['confusion_5way']['table'][e][c]:>11}" for c in cols))
    lines += ["", "By stratum:"]
    lines.append(f"  {'group':16}{'n':>4}{'inel':>6}  {'recall':>26}  {'precision':>26}  {'accuracy':>8}  {'baseline':>8}  fails")
    for g, m in rep["by_group"].items():
        acc = m["binary_accuracy"]["value"]
        base = m["baseline_always_eligible"]["binary_accuracy"]["value"]
        lines.append(
            f"  {g:16}{m['n']:>4}{m['n_ineligible']:>6}  {_pct(m['ineligible_recall']):>26}  "
            f"{_pct(m['ineligible_precision']):>26}  {(100 * acc if acc is not None else 0):>7.1f}%  "
            f"{(100 * base if base is not None else 0):>7.1f}%  {m['failures']}")
    f = rep["failures"]
    lines += ["", f"Failures: {f['count']}" + (f" ({', '.join(f'{k} {v}' for k, v in f['by_kind'].items())})" if f["count"] else "")]
    for x in f["list"]:
        lines.append(f"  #{x['n']} {x['full_name']}: {x['kind']}: {x['detail']}")
    lines += ["", "Intervals are 95% Wilson. " + rep["note"], f"Results file: {result['path']}"]
    return "\n".join(lines)
