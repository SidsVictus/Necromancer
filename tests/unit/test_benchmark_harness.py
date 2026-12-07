"""The benchmark harness: scoring, label import, status and the CLI, all on made-up data.

The fixtures named benchmark_TESTDATA_* are invented repos with invented labels.
They are flagged test_data and can never be scored against the real draw.
"""
import asyncio
import json
import shutil
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from necromancer.scripts import archivist_benchmark as h

FIX = Path(__file__).parent.parent / "fixtures"
DRAW = FIX / "benchmark_TESTDATA_draw.json"
LABELS = FIX / "benchmark_TESTDATA_labels.json"


def test_fixtures_are_marked_as_test_data():
    for path in (DRAW, LABELS):
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["test_data"] is True and "TEST DATA" in data["what"]
    rows = json.loads(DRAW.read_text(encoding="utf-8"))["rows"]
    assert all(r["full_name"].startswith("testdata-fake/") for r in rows)


# ---- statistics --------------------------------------------------------------

def test_wilson_interval_matches_known_values():
    lo, hi = h.wilson(8, 10)
    assert lo == pytest.approx(0.490, abs=0.002) and hi == pytest.approx(0.943, abs=0.002)
    lo, hi = h.wilson(0, 5)
    assert lo == 0.0 and hi == pytest.approx(0.434, abs=0.002)
    assert h.wilson(0, 0) is None


def _rec(expected, predicted, failure=None, group="jar"):
    return {"n": 1, "full_name": "x/y", "group": group, "expected": expected,
            "expected_binary": h.to_binary(expected), "predicted": predicted,
            "predicted_binary": h.to_binary(predicted), "correct_5way": predicted == expected,
            "failure": failure, "failure_detail": "boom" if failure else ""}


def test_failures_count_as_wrong_on_both_sides():
    recs = [_rec("ABANDONED", "FAIL", "timeout"), _rec("MAINTAINED", "FAIL", "error"),
            _rec("DEAD", "DEAD"), _rec("COMPLETE", "COMPLETE")]
    rep = h.compute_report(recs)
    o = rep["overall"]
    assert o["counts"] == {"tp": 1, "fp": 1, "fn": 1, "tn": 1}
    assert o["ineligible_recall"]["value"] == 0.5 and o["ineligible_precision"]["value"] == 0.5
    assert o["binary_accuracy"]["value"] == 0.5
    assert o["baseline_always_eligible"]["binary_accuracy"]["value"] == 0.5
    assert o["baseline_always_eligible"]["ineligible_recall"]["value"] == 0.0
    assert rep["failures"]["by_kind"] == {"timeout": 1, "error": 1}
    assert rep["confusion_5way"]["table"]["ABANDONED"]["FAIL"] == 1


def test_failure_kinds():
    assert h.failure_kind("MAINTAINED", "") is None
    assert h.failure_kind("UNKNOWN", "LLM classification failed after retries: TimeoutException") == "timeout"
    assert h.failure_kind("UNKNOWN", "LLM classification failed after retries: ValueError") == "unparseable"
    assert h.failure_kind("UNKNOWN", "LLM classification failed after retries: HTTPStatusError") == "error"
    assert h.failure_kind("UNKNOWN", "No reason provided") == "unparseable"


def test_snapshot_dates_reach_the_archivist_as_datetimes():
    # "2026-09-12 10:00:00.000000" used to parse to nothing, so the prompt said 0 days.
    row = json.loads(DRAW.read_text(encoding="utf-8"))["rows"][0]
    repo = h.repo_from_row(row)
    assert repo.pushed_at == datetime(2026, 9, 12, 10, 0)
    assert repo.license == "MIT" and json.loads(repo.topics) == ["test-data"]


# ---- the run, with a fake Archivist --------------------------------------------

class FakeArchivist:
    """Stands in for the production Archivist. Answers by script, never calls a model."""

    provider = SimpleNamespace(model="fake-model-1")

    def __init__(self, answers):
        self.answers = answers

    def _format_prompt(self, repo):
        return f"prompt for {repo.full_name}"

    async def classify(self, repo):
        what = self.answers[repo.full_name]
        if what == "hang":
            await asyncio.sleep(5)
        if what == "crash":
            raise RuntimeError("provider exploded")
        status, reason = what
        return SimpleNamespace(status=SimpleNamespace(value=status), reason=reason)

    async def close(self):
        pass


def _answers():
    names = [r["full_name"] for r in json.loads(DRAW.read_text(encoding="utf-8"))["rows"]]
    return {
        names[0]: ("MAINTAINED", "alive"),
        names[1]: "hang",                                   # timeout
        names[2]: ("ABANDONED", "stale"),
        names[3]: ("UNKNOWN", "LLM classification failed after retries: ValueError"),
        names[4]: "crash",
        names[5]: ("DEAD", "never asked: no label"),
    }


def test_run_scores_and_writes_a_results_file(tmp_path):
    res = asyncio.run(h.run_benchmark(
        "fake", None, timeout=0.2, draw_path=DRAW, labels_path=LABELS, out_dir=tmp_path,
        archivist=FakeArchivist(_answers()), echo=lambda s: None))
    data = json.loads(Path(res["path"]).read_text(encoding="utf-8"))
    assert data["complete"] is True and data["test_data"] is True
    for key in ("provider", "model", "prompt_version", "draw_seed", "date", "labels_sha256"):
        assert data[key] not in (None, "")
    assert data["model"] == "fake-model-1"
    assert len(data["rows"]) == 5          # the skipped sixth repo is not scored
    o = data["report"]["overall"]
    # labels: MAINTAINED, COMPLETE, ABANDONED, COMPLETE, DEAD
    # answers: MAINTAINED, timeout, ABANDONED, unparseable, crash
    assert o["n_ineligible"] == 2 and o["counts"]["tp"] == 1 and o["counts"]["fn"] == 1
    assert o["counts"]["fp"] == 2          # failures on ELIGIBLE rows count against precision
    assert data["report"]["failures"]["by_kind"] == {"timeout": 1, "unparseable": 1, "error": 1}
    assert set(data["report"]["by_group"]) == {"jar", "stale 1y-2y", "stale 4y-8y"}
    text = h.format_report(res)
    assert "TEST DATA" in text and "always ELIGIBLE" in text and "INELIGIBLE recall" in text


def test_run_limit(tmp_path):
    res = asyncio.run(h.run_benchmark(
        "fake", None, limit=2, timeout=0.2, draw_path=DRAW, labels_path=LABELS, out_dir=tmp_path,
        archivist=FakeArchivist(_answers()), echo=lambda s: None))
    assert [r["n"] for r in res["rows"]] == [1, 2]


def test_run_refuses_without_labels(tmp_path):
    with pytest.raises(h.BenchmarkError, match="No labels yet"):
        asyncio.run(h.run_benchmark("fake", None, draw_path=DRAW, labels_path=tmp_path / "none.json",
                                    out_dir=tmp_path, archivist=FakeArchivist({})))
    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps({"test_data": True, "labels": []}))
    with pytest.raises(h.BenchmarkError, match="No labels yet"):
        asyncio.run(h.run_benchmark("fake", None, draw_path=DRAW, labels_path=empty,
                                    out_dir=tmp_path, archivist=FakeArchivist({})))


def test_run_refuses_to_mix_test_labels_with_a_real_draw(tmp_path):
    real = json.loads(DRAW.read_text(encoding="utf-8"))
    real.pop("test_data")
    path = tmp_path / "draw.json"
    path.write_text(json.dumps(real))
    with pytest.raises(h.BenchmarkError, match="test data"):
        asyncio.run(h.run_benchmark("fake", None, draw_path=path, labels_path=LABELS,
                                    out_dir=tmp_path, archivist=FakeArchivist(_answers())))


# ---- import and status -----------------------------------------------------------

def _draw():
    return json.loads(DRAW.read_text(encoding="utf-8"))


def test_import_accepts_the_new_and_the_old_export(tmp_path):
    names = [r["full_name"] for r in _draw()["rows"]]
    new = {"form": "necromancer-benchmark-labels", "exported_at": "2000-01-01", "labels": [
        {"full_name": names[0], "expected": "COMPLETE", "reason": "done"},
        {"full_name": names[1], "expected": None, "reason": "", "skipped": True},
        {"full_name": "not/in-draw", "expected": "DEAD", "reason": ""}]}
    old = [{"full_name": names[2], "expected": "DEAD", "reason": "archived"}]
    out = tmp_path / "labels.json"
    p1, p2 = tmp_path / "a.json", tmp_path / "b.json"
    p1.write_text(json.dumps(new))
    p2.write_text(json.dumps(old))
    r = h.import_labels(p1, _draw(), out)
    assert r["labelled"] == 1 and r["unknown"] == ["not/in-draw"]
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["test_data"] is True and saved["labels"][0]["label"] == "COMPLETE"
    assert any(x.get("skipped") for x in saved["labels"])
    # The old export lacks names[0], so importing it would drop that label: refused.
    with pytest.raises(h.BenchmarkError, match="--replace"):
        h.import_labels(p2, _draw(), out)
    r = h.import_labels(p2, _draw(), out, force=True)
    assert r["dropped"] == 1 and r["added"] == 1


def test_import_rejects_unknown_label_names(tmp_path):
    p = tmp_path / "x.json"
    p.write_text(json.dumps([{"full_name": _draw()["rows"][0]["full_name"], "expected": "ALIVE"}]))
    with pytest.raises(h.BenchmarkError, match="Unknown labels"):
        h.import_labels(p, _draw(), tmp_path / "out.json")


def test_status_counts_per_group():
    st = h.label_status(_draw(), json.loads(LABELS.read_text(encoding="utf-8")))
    assert st["labelled"] == 5 and st["ineligible"] == 2 and st["skipped"] == 1
    assert st["by_group"]["jar"] == {"rows": 2, "labelled": 2, "ineligible": 0}
    assert st["by_group"]["stale 4y-8y"] == {"rows": 2, "labelled": 1, "ineligible": 1}
    assert st["ready"] is False and st["not_ready_because"]


# ---- the CLI -------------------------------------------------------------------

@pytest.fixture
def cli(tmp_path, monkeypatch):
    from necromancer.commands import benchmark as cmd
    from necromancer.scripts import draw_benchmark_set as drawing

    draw_path = tmp_path / "draw.json"
    shutil.copy(DRAW, draw_path)
    monkeypatch.setattr(drawing, "DRAW_PATH", draw_path)
    monkeypatch.setattr(h, "DRAW_PATH", draw_path)
    monkeypatch.setattr(h, "LABELS_PATH", tmp_path / "labels.json")
    monkeypatch.setattr(h, "OUT_DIR", tmp_path / "results")
    monkeypatch.setattr(cmd, "_init_db", lambda: None)

    async def no_github():
        return False, "GitHub rejected the token (401 Bad credentials)."
    monkeypatch.setattr(cmd, "_token_check", no_github)

    import typer
    app = typer.Typer()
    cmd.register(app)
    return app, tmp_path, monkeypatch, cmd


def test_cli_run_refuses_with_no_labels(cli):
    app, *_ = cli
    result = CliRunner().invoke(app, ["benchmark", "run", "--provider", "fake"])
    assert result.exit_code == 1
    assert "No labels yet" in result.output


def test_cli_import_status_and_run(cli):
    app, tmp_path, monkeypatch, cmd = cli
    names = [r["full_name"] for r in _draw()["rows"]]
    export = tmp_path / "export.json"
    export.write_text(json.dumps({"labels": [
        {"full_name": names[0], "expected": "MAINTAINED", "reason": ""},
        {"full_name": names[2], "expected": "ABANDONED", "reason": ""}]}))
    runner = CliRunner()
    r = runner.invoke(app, ["benchmark", "import-labels", str(export)])
    assert r.exit_code == 0, r.output
    r = runner.invoke(app, ["benchmark", "status", "--offline"])
    assert r.exit_code == 0 and "Labelled: 2 of 6" in r.output and "Not ready" in r.output

    async def fake_make(provider, model):
        return FakeArchivist(_answers())
    monkeypatch.setattr(h, "_make_archivist", fake_make)
    r = runner.invoke(app, ["benchmark", "run", "--provider", "fake", "--timeout", "0.2"])
    assert r.exit_code == 0, r.output
    assert "INELIGIBLE recall" in r.output and "always ELIGIBLE" in r.output
    assert list((tmp_path / "results").glob("benchmark_fake_*.json"))


def test_cli_status_says_when_the_token_is_rejected(cli, tmp_path):
    app, tmp, monkeypatch, cmd = cli
    draw = _draw()
    draw["slots"] = [{"slot": "v2-stale-001", "stratum": "stale", "filled": False}]
    (tmp / "draw.json").write_text(json.dumps(draw))
    r = CliRunner().invoke(app, ["benchmark", "status"])
    assert "empty slots: 1" in r.output and "rejected the token" in r.output


# ---- the production Archivist with a fake provider (no network, no model) ------------

class DictProvider:
    """A provider double: hands back a fixed JSON answer and records each prompt."""

    name, model = "fake", "fake-model-2"

    def __init__(self):
        self.prompts = []

    async def classify(self, prompt):
        self.prompts.append(prompt)
        return {"verdict": "INELIGIBLE", "status": "ABANDONED", "reason": "test double"}

    async def close(self):
        pass


def test_real_archivist_reads_the_snapshot_with_ages_from_the_draw_date(tmp_path):
    from necromancer.agents.archivist import Archivist

    draw = _draw()
    for r in draw["rows"]:
        r["drawn_at"] = "2026-01-01"
    draw_path = tmp_path / "draw.json"
    draw_path.write_text(json.dumps(draw))
    provider = DictProvider()
    res = asyncio.run(h.run_benchmark(
        "fake", None, limit=3, draw_path=draw_path, labels_path=LABELS, out_dir=tmp_path,
        archivist=Archivist(provider), echo=lambda s: None))
    assert res["meta"]["prompt_version"] not in (None, "unknown")
    # Row 3 was pushed 2025-06-01: 214 days before the 2026-01-01 draw, whatever today is.
    assert "2025-06-01 (214 days ago)" in provider.prompts[2]
    assert "testdata-fake/not-a-real-repo-03" in provider.prompts[2]
    assert [r["predicted"] for r in res["rows"]] == ["ABANDONED"] * 3
    assert res["rows"][0]["clock"] == "2026-01-01"
