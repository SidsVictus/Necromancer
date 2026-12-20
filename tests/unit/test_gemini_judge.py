"""tools/checks/gemini_judge.py: how Gemini Decision 2's probabilities become verdicts, and what a run writes.

No request reaches Google: every run here uses a fake transport and a throwaway database.
"""
import importlib.util
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from necromancer.agents.providers import Env
from necromancer.db.models import Base, Repo, RepoStatus

TOOLS = Path(__file__).resolve().parents[2] / "tools" / "checks"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod            # dataclasses look their module up here
    spec.loader.exec_module(mod)
    return mod


gj = _load("gemini_judge")

README = ("# Widget\n\nWidget converts CSV files to Parquet. It streams rows so large files fit in memory.\n\n"
          "## Install\n\npip install widget\n\n## Use\n\nwidget in.csv out.parquet\n")


def status_p(m=0.0, c=0.0, a=0.0, d=0.0, g=0.0):
    return {"MAINTAINED": m, "COMPLETE": c, "ABANDONED": a, "DEAD": d, "GENERATED": g}


def kind_p(project=0.0, script=0.0, cat=0.0, personal=0.0, nothing=0.0):
    return {"project": project, "script_output": script, "catalogue": cat, "personal_or_site": personal,
            "nothing": nothing}


# ---------------------------------------------------------------------------
# decide()
# ---------------------------------------------------------------------------

def test_show_takes_the_likelier_eligible_status():
    d = gj.decide(status_p(m=0.1, c=0.7, a=0.1, d=0.1), kind_p(project=0.95, personal=0.05))
    assert d.verdict == "show" and d.status == RepoStatus.COMPLETE
    assert d.confidence == pytest.approx(0.8)
    d = gj.decide(status_p(m=0.5, c=0.3, d=0.2), kind_p(project=1.0))
    assert d.status == RepoStatus.MAINTAINED


def test_eligible_share_is_summed_not_the_single_top_answer():
    # The top single answer is ABANDONED, but 0.6 of the belief says eligible.
    d = gj.decide(status_p(m=0.3, c=0.3, a=0.4), kind_p(project=1.0))
    assert d.verdict == "show"
    # The top single answer is COMPLETE, but most of the belief says not eligible: held, not shown.
    d = gj.decide(status_p(m=0.01, c=0.46, a=0.30, d=0.23), kind_p(project=0.8, personal=0.2))
    assert d.verdict == "hold" and d.status == RepoStatus.UNKNOWN
    assert d.reason.startswith("held for a person")


def test_hide_status_follows_the_kind():
    assert gj.decide(status_p(a=0.6, d=0.4), kind_p(personal=0.9, project=0.1)).status == RepoStatus.DEAD
    assert gj.decide(status_p(g=0.2, d=0.8), kind_p(cat=0.7, project=0.3)).status == RepoStatus.GENERATED
    assert gj.decide(status_p(a=0.7, d=0.3), kind_p(script=0.6, project=0.4)).status == RepoStatus.GENERATED
    assert gj.decide(status_p(a=0.3, g=0.7), kind_p(nothing=0.9, project=0.1)).status == RepoStatus.DEAD
    assert gj.decide(status_p(a=0.6, d=0.3, c=0.1), kind_p(project=1.0)).status == RepoStatus.ABANDONED
    assert gj.decide(status_p(a=0.2, d=0.5, g=0.2, c=0.1), kind_p(project=1.0)).status == RepoStatus.DEAD
    d = gj.decide(status_p(d=0.9, c=0.1), kind_p(personal=1.0))
    assert d.verdict == "hide" and d.confidence == pytest.approx(0.9)


def test_eligible_but_not_a_project_or_doubted_by_the_rules_is_held():
    d = gj.decide(status_p(c=0.8, d=0.2), kind_p(personal=0.6, project=0.4))
    assert d.verdict == "hold" and "personal_or_site" in d.reason
    d = gj.decide(status_p(c=0.8, d=0.2), kind_p(project=1.0), rules_flag="a GitHub profile page (name)")
    assert d.verdict == "hold" and "GitHub profile page" in d.reason


def test_thresholds_are_adjustable_and_incomplete_answers_refused():
    p = status_p(c=0.55, d=0.45)
    assert gj.decide(p, kind_p(project=1.0)).verdict == "hold"
    assert gj.decide(p, kind_p(project=1.0), show_at=0.5).verdict == "show"
    with pytest.raises(ValueError):
        gj.decide({"COMPLETE": 1.0}, kind_p(project=1.0))
    with pytest.raises(ValueError):
        gj.decide(status_p(c=1.0), {})


def test_no_dashes_in_the_reasons():
    for d in (gj.decide(status_p(c=0.9, d=0.1), kind_p(project=1.0)),
              gj.decide(status_p(d=0.9, c=0.1), kind_p(personal=1.0)),
              gj.decide(status_p(c=0.5, d=0.5), kind_p(project=1.0))):
        assert "\u2013" not in d.reason and "\u2014" not in d.reason


def test_questions_are_the_exams_word_for_word():
    exam = _load("trial_gemini_exam")
    assert gj.QUESTIONS == exam.QUESTIONS and gj.URL == exam.URL and gj.MODEL == exam.MODEL
    assert gj.ANSWER_FORMAT.pattern == exam.ANSWER_FORMAT.pattern


def test_failure_kinds():
    assert gj.failure_kind(429, {"error": {"message": "per minute"}}) == "retry"
    assert gj.failure_kind(429, {"error": {"message": "GenerateRequestsPerDayPerProject"}}) == "daily"
    assert gj.failure_kind(503, {}) == "retry" and gj.failure_kind(0, {}) == "retry"
    assert gj.failure_kind(401, {}) == "fatal" and gj.failure_kind(404, {}) == "fatal"
    assert gj.failure_kind(400, {"error": {"code": "safety"}}) == "refused"


def test_quota_day_is_pacific(tmp_path):
    # 07:59 UTC on 20 Dec is 23:59 on 19 Dec in California; two minutes later it is the 20th there.
    t = datetime(2026, 12, 20, 7, 59, tzinfo=timezone.utc).timestamp()
    clock = [t]
    q = gj.Quota(tmp_path / "quota.json", cap=2, clock=lambda: clock[0])
    assert q.today() == "2026-12-19"
    q.spend()
    q.spend()
    assert q.left() == 0
    assert 0 < q.seconds_to_reset() <= 180
    clock[0] += 120
    assert q.today() == "2026-12-20" and q.left() == 2
    again = gj.Quota(tmp_path / "quota.json", cap=2, clock=lambda: clock[0] - 120)
    assert again.left() == 0          # the count survives a restart


# ---------------------------------------------------------------------------
# Runs against a throwaway database
# ---------------------------------------------------------------------------

@pytest.fixture
def db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    yield factory
    engine.dispose()
    os.unlink(path)


def add(factory, i, name, status, by, quality=0.5, **kw):
    with factory() as s:
        fields = dict(github_id=i, full_name=name, description="Convert CSV files to Parquet", stars=12,
                      language="Python", readme=README, status=status, classified_by=by, quality_score=quality,
                      archived=False, pushed_at=datetime(2025, 3, 1), created_at=datetime(2022, 1, 1))
        fields.update(kw)
        r = Repo(**fields)
        s.add(r)
        s.commit()
        return r.id


ANSWERS = {
    "o/good": (status_p(m=0.1, c=0.8, d=0.1), kind_p(project=0.97, personal=0.03)),
    "o/homework": (status_p(c=0.05, d=0.95), kind_p(personal=0.95, project=0.05)),
    "o/unsure": (status_p(c=0.5, a=0.3, d=0.2), kind_p(project=0.9, personal=0.1)),
    "o/hosted": (status_p(c=0.9, d=0.1), kind_p(project=1.0)),
    "o/new": (status_p(m=0.7, c=0.2, d=0.1), kind_p(project=1.0)),
}


class FakeGemini:
    def __init__(self, code=200, error=None):
        self.calls, self.code, self.error = [], code, error

    def __call__(self, url, body, headers, timeout):
        sent = json.loads(body)
        name = sent["input"].split("Name: ", 1)[1].split("\n", 1)[0]
        self.calls.append(name)
        assert headers["x-goog-api-key"] == "k-123" and sent["questions"] == gj.QUESTIONS
        if self.code != 200:
            return self.code, {"error": {"message": self.error or "nope k-123"}}
        sp, kp = ANSWERS[name]
        return 200, {"answers": {"status": {"type": "choice", "probabilities": sp},
                                 "kind": {"type": "choice", "probabilities": kp}},
                     "usage": {"total_input_tokens": 1900}}


def run(factory, tmp_path, queue, transport, *extra):
    args = gj.build_parser().parse_args(["run", "--queue", queue, *extra])
    return gj.cmd_run(args, transport=transport, factory=factory, env=Env({"GEMINI_API_KEY": "k-123"}),
                      files=gj.Files(tmp_path), sleep=lambda s: None)


def row(factory, rid):
    with factory() as s:
        return gj.snapshot(s.get(Repo, rid))


def lines(path):
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def test_queues_pick_the_right_rows(db):
    a = add(db, 1, "o/good", "COMPLETE", "local:nemotron-bolt", quality=0.2)
    b = add(db, 2, "o/homework", "MAINTAINED", "local:nemotron-bolt", quality=0.9)
    d1 = add(db, 3, "o/hidden", "DEAD", "local:nemotron-bolt")
    h = add(db, 4, "o/hosted", "COMPLETE", "nim:nvidia/nemotron-3.5-bolt-e4b")
    d2 = add(db, 5, "o/hostedhide", "DEAD", "nim:nvidia/nemotron-3.5-bolt-e4b")
    n = add(db, 6, "o/new", "UNKNOWN", None)
    add(db, 7, "o/rule", "NOTHING_TO_READ", "kind-rule")
    with db() as s:
        assert gj.queue_ids(s, "site-pool") == [b, a]          # best-made first
        assert gj.queue_ids(s, "hosted-shows") == [h]
        assert set(gj.queue_ids(s, "bolt-hides")) == {d1, d2}
        assert gj.queue_ids(s, "unread") == [n]


def test_run_writes_verdicts_backs_up_and_can_be_undone(db, tmp_path):
    good = add(db, 1, "o/good", "MAINTAINED", "local:nemotron-bolt", summary="Turns CSV into Parquet.")
    hw = add(db, 2, "o/homework", "COMPLETE", "local:nemotron-bolt", summary="A homework app.")
    unsure = add(db, 3, "o/unsure", "COMPLETE", "local:nemotron-bolt")
    fake = FakeGemini()
    assert run(db, tmp_path, "site-pool", fake) == 0
    assert sorted(fake.calls) == ["o/good", "o/homework", "o/unsure"]

    g, w, u = row(db, good), row(db, hw), row(db, unsure)
    assert g["status"] == "COMPLETE" and g["classified_by"] == gj.JUDGE and g["prompt_version"] == gj.QUESTION_SET
    assert g["summary"] == "Turns CSV into Parquet."          # a local judge's words may stay
    assert g["analyzed_at"] and g["confidence"] == pytest.approx(0.9) and g["last_error"] is None
    assert w["status"] == "DEAD" and w["reason"].startswith("Gemini Decision 2: hidden")
    assert u["status"] == "UNKNOWN" and u["analyzed_at"] is None and "held for a person" in u["last_error"]

    backup = lines(tmp_path / "previous_verdicts.jsonl")
    assert {b["before"]["status"] for b in backup} == {"MAINTAINED", "COMPLETE"}
    answers = lines(tmp_path / "answers.jsonl")
    assert len(answers) == 3 and all(a["status_p"] and a["kind_p"] for a in answers)
    assert {a["verdict"] for a in answers} == {"show", "hide", "hold"}

    with db() as s:                                          # judged rows leave every queue
        assert gj.queue_ids(s, "site-pool") == [] and gj.queue_ids(s, "unread") == []
    assert run(db, tmp_path, "site-pool", fake) == 0 and len(fake.calls) == 3

    args = gj.build_parser().parse_args(["restore", "--yes"])
    assert gj.cmd_restore(args, factory=db, files=gj.Files(tmp_path)) == 0
    g = row(db, good)
    assert g["status"] == "MAINTAINED" and g["classified_by"] == "local:nemotron-bolt"
    assert row(db, unsure)["status"] == "COMPLETE"


def test_hosted_judges_words_are_cleared(db, tmp_path):
    h = add(db, 1, "o/hosted", "COMPLETE", "nim:nvidia/nemotron-3.5-bolt-e4b", summary="hosted words",
            category="tools", audience="devs")
    assert run(db, tmp_path, "hosted-shows", FakeGemini()) == 0
    r = row(db, h)
    assert r["status"] == "COMPLETE" and r["classified_by"] == gj.JUDGE
    assert r["summary"] is None and r["category"] is None and r["audience"] is None
    assert lines(tmp_path / "previous_verdicts.jsonl")[0]["before"]["summary"] == "hosted words"


def test_unread_runs_the_free_checks_first(db, tmp_path):
    arch = add(db, 1, "o/archived", "UNKNOWN", None, archived=True)
    thin = add(db, 2, "o/thin", "UNKNOWN", None, readme="# thin", description=None, topics=None)
    new = add(db, 3, "o/new", "UNKNOWN", None)
    fake = FakeGemini()
    assert run(db, tmp_path, "unread", fake) == 0
    assert fake.calls == ["o/new"]
    assert row(db, arch)["classified_by"] == "heuristic" and row(db, arch)["status"] != "UNKNOWN"
    assert row(db, thin)["status"] == "NOTHING_TO_READ" and row(db, thin)["classified_by"] == "kind-rule"
    assert row(db, new)["status"] == "MAINTAINED" and row(db, new)["classified_by"] == gj.JUDGE


def test_limit_and_stop_file(db, tmp_path):
    for i, name in enumerate(["o/good", "o/homework", "o/unsure"], 1):
        add(db, i, name, "COMPLETE", "local:nemotron-bolt")
    fake = FakeGemini()
    assert run(db, tmp_path, "site-pool", fake, "--limit", "1") == 0 and len(fake.calls) == 1
    (tmp_path / "STOP_GEMINI").write_text("stop")
    assert run(db, tmp_path, "site-pool", fake) == 0 and len(fake.calls) == 1


def test_daily_quota_refusal_writes_nothing(db, tmp_path):
    rid = add(db, 1, "o/good", "COMPLETE", "local:nemotron-bolt")
    fake = FakeGemini(code=429, error="Quota exceeded: GenerateRequestsPerDayPerProjectPerModel")
    assert run(db, tmp_path, "site-pool", fake, "--exit-at-cap") == 0
    assert len(fake.calls) == 1 and row(db, rid)["classified_by"] == "local:nemotron-bolt"
    assert json.loads((tmp_path / "quota.json").read_text())["requests"] >= gj.DAILY_CAP


def test_bad_key_stops_the_run(db, tmp_path):
    rid = add(db, 1, "o/good", "COMPLETE", "local:nemotron-bolt")
    add(db, 2, "o/homework", "COMPLETE", "local:nemotron-bolt")
    fake = FakeGemini(code=403)
    assert run(db, tmp_path, "site-pool", fake) == 2
    assert len(fake.calls) == 1 and row(db, rid)["classified_by"] == "local:nemotron-bolt"
    assert "k-123" not in (tmp_path / "answers.jsonl").read_text()


def test_a_refused_repo_is_held(db, tmp_path):
    rid = add(db, 1, "o/good", "COMPLETE", "local:nemotron-bolt")
    assert run(db, tmp_path, "site-pool", FakeGemini(code=400, error="blocked for safety")) == 0
    r = row(db, rid)
    assert r["status"] == "UNKNOWN" and r["classified_by"] == gj.JUDGE and "would not answer" in r["reason"]


def test_a_row_changed_meanwhile_is_not_overwritten(db, tmp_path):
    rid = add(db, 1, "o/good", "COMPLETE", "local:nemotron-bolt")
    before = row(db, rid) | {"status": "MAINTAINED"}
    d = gj.decide(status_p(d=1.0), kind_p(personal=1.0))
    assert gj.write_decision(db, gj.Files(tmp_path), rid, before, d, "site-pool") == "changed"
    assert row(db, rid)["status"] == "COMPLETE"


def test_sweep_rule_holds_thin_sweep_finds():
    from types import SimpleNamespace as NS
    base = dict(full_name="a/tool", description="A command line tool for converting files between formats",
                topics=["cli"], readme="x" * 600, size_kb=200)
    assert "sweep find with only 3 commits" in gj.rules_flag_for(NS(**base, source="census-trial", total_commits=3))
    assert gj.rules_flag_for(NS(**base, source="census-trial", total_commits=6)) is None
    assert gj.rules_flag_for(NS(**base, source="sampler", total_commits=1)) is None
