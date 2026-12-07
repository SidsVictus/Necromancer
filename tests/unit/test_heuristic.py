"""Unit tests for heuristic_filter.py (Section 2)."""
import pytest
from necromancer.utils.heuristic_filter import (
    heuristic_classify,
    should_skip_llm,
    _contains_deprecation_notice,
    _contains_wip_markers,
    deprecation_notice,
    soft_signals,
    HeuristicResult,
    SMALL_REPO_THRESHOLD,
)
from necromancer.db.models import Repo, RepoStatus


class TestDeprecationNotice:
    def test_archived_true_returns_dead(self, archived_repo):
        result = heuristic_classify(archived_repo)
        assert result is not None
        assert result.status == RepoStatus.DEAD
        assert result.confidence == 1.0
        assert "archived=true" in result.reasons[0]

    def test_deprecated_in_readme(self, deprecated_repo):
        result = heuristic_classify(deprecated_repo)
        assert result is not None
        assert result.status == RepoStatus.DEAD
        assert result.confidence == 0.95

    def test_superseded_by_notice(self, tmp_db):
        repo = Repo(
            github_id=11111,
            full_name="test/superseded",
            description="",
            stars=100,
            readme="Superseded by new-lib. Use that instead.",
            status=RepoStatus.UNKNOWN,
        )
        tmp_db.add(repo)
        tmp_db.commit()
        result = heuristic_classify(repo)
        assert result is not None
        assert result.status == RepoStatus.DEAD

    def test_no_deprecation_notice(self, healthy_repo):
        result = heuristic_classify(healthy_repo)
        # Healthy repo should not be caught by deprecation
        if result is not None:
            assert result.status != RepoStatus.DEAD or "deprecation" not in " ".join(result.reasons).lower()


class TestLooseProseIsNotDeprecation:
    """Bug 6.1: sentences from real READMEs that the old patterns marked DEAD."""

    @pytest.mark.parametrize("text", [
        "If wifi is available it can use that instead.",
        "`ha_config_set_yaml` has been moved to [beta](docs/beta.md).",
        "Tests with statements and method calls removed to help identify broken tests",
        "PostHog, Pingdom and Datadog, replaced by one self-hosted temps binary",
        "Development moved to Codeberg.",
        "Use `demo` instead of `aat` when needed",
        "It is available in both legacy (deprecated) and CSI version.",
        "The `foo()` call is deprecated; see the changelog.",
    ])
    def test_ordinary_prose_passes(self, text):
        assert deprecation_notice(text, None) is None

    @pytest.mark.parametrize("text", [
        "**This project is deprecated.** Use new-lib instead.",
        "This repository is no longer maintained.",
        "# daq-proc (deprecated)\n\nUse the underlying libraries instead.",
        "Deprecated in favour of `newthing`.",
        "> **Unmaintained**",
        "DEPRECATED: use foo",
        "The library has been superseded by bar.",
        "We are no longer maintaining this project.",
    ])
    def test_explicit_notices_are_caught(self, text):
        assert deprecation_notice(text, None) is not None

    def test_notice_in_description(self):
        assert deprecation_notice(None, "[DEPRECATED] Old client for the v1 API") is not None

    def test_notice_far_down_the_readme_is_ignored(self):
        readme = "# Tool\n\n" + "Prose. " * 100 + "\nThis project is deprecated."
        assert deprecation_notice(readme, None) is None


class TestWipMarkers:
    def test_wip_in_readme(self):
        assert _contains_wip_markers("This is a work in progress project")
        assert _contains_wip_markers("TODO: implement feature X")
        assert _contains_wip_markers("Under construction")
        assert _contains_wip_markers("Alpha version - not ready")

    def test_wip_is_a_whole_word(self):
        assert not _contains_wip_markers("Swipe left to dismiss")
        assert not _contains_wip_markers("A to-do list app with reminders")
        assert not _contains_wip_markers("Add items to your todo list: it syncs")
        assert _contains_wip_markers("Status: WIP")

    def test_no_wip_markers(self):
        assert not _contains_wip_markers("A stable, production-ready library")
        assert not _contains_wip_markers(None)
        assert not _contains_wip_markers("")


class TestSoftSignals:
    """Soft signals are notes for the Archivist; they never decide a status (bug 6.2).

    The old rule returned ABANDONED at 0.7 confidence, below the 0.75 skip
    threshold, so it could never fire. The owner's rule is that the heuristic
    only catches the obvious, and "no licence, tiny, no manifest" is not obvious.
    """

    def _bare(self, tmp_db, **kw):
        repo = Repo(
            github_id=kw.pop("github_id", 22222),
            full_name="test/bare",
            description="Bare repo",
            stars=10,
            readme=kw.pop("readme", None),
            license=kw.pop("license", None),
            deps=kw.pop("deps", None),
            size_kb=kw.pop("size_kb", 100),
            status=RepoStatus.UNKNOWN,
        )
        tmp_db.add(repo)
        tmp_db.commit()
        return repo

    def test_three_signals_go_to_the_llm(self, tmp_db):
        repo = self._bare(tmp_db)
        assert len(soft_signals(repo)) >= 3
        assert heuristic_classify(repo) is None

    def test_every_signal_still_goes_to_the_llm(self, tmp_db):
        repo = self._bare(tmp_db, readme="WIP", size_kb=SMALL_REPO_THRESHOLD - 1)
        assert len(soft_signals(repo)) == 5
        assert heuristic_classify(repo) is None
        assert should_skip_llm(heuristic_classify(repo)) is False

    def test_healthy_repo_reaches_the_llm(self, healthy_repo):
        signals = soft_signals(healthy_repo)
        assert "No license" not in signals and "No parseable dependency manifest" not in signals
        assert heuristic_classify(healthy_repo) is None

    def test_tiny_repo_signal_named(self, tmp_db):
        repo = self._bare(tmp_db, readme="A" * 150, license="MIT", deps='{"x": 1}', size_kb=SMALL_REPO_THRESHOLD - 1)
        assert soft_signals(repo) == [f"Very small repo (<{SMALL_REPO_THRESHOLD}KB)"]


class TestLinkDumpDetection:
    def _repo(self, tmp_db, readme, github_id=77777, **kw):
        repo = Repo(
            github_id=github_id,
            full_name=kw.pop("full_name", "test/linkdump"),
            description=kw.pop("description", "A curated list of my stars, updated automatically"),
            stars=43,
            readme=readme,
            license=kw.pop("license", "MIT"),
            deps=kw.pop("deps", '{"pkg": "1.0"}'),
            size_kb=kw.pop("size_kb", 100),
            status=RepoStatus.UNKNOWN,
            **kw,
        )
        tmp_db.add(repo)
        tmp_db.commit()
        return repo

    @staticmethod
    def _dump_readme(n_links=60):
        return "\n".join(f"- [proj{i}](https://github.com/u/{i})" for i in range(n_links))

    def test_pure_link_dump_is_generated_and_skips_llm(self, tmp_db):
        repo = self._repo(tmp_db, self._dump_readme())
        result = heuristic_classify(repo)
        assert result is not None
        assert result.status == RepoStatus.GENERATED
        assert result.confidence == 0.9
        assert "link-ratio 100%" in result.reasons[0]
        assert should_skip_llm(result) is True

    def test_link_dump_beats_license_deps_and_size_signals(self, tmp_db):
        """A dump with license+deps+normal size would otherwise reach the LLM."""
        repo = self._repo(tmp_db, self._dump_readme())
        result = heuristic_classify(repo)
        assert result is not None
        assert result.status == RepoStatus.GENERATED

    def test_just_below_threshold_is_not_flagged(self, tmp_db):
        lines = [f"- [a{i}](https://x.com/{i})" for i in range(59)]
        lines += [f"Prose sentence number {i} about the tool." for i in range(41)]
        repo = self._repo(tmp_db, "\n".join(lines), github_id=77778)
        result = heuristic_classify(repo)
        assert result is None or result.status != RepoStatus.GENERATED

    def test_prose_readme_is_not_flagged(self, healthy_repo):
        result = heuristic_classify(healthy_repo)
        assert result is None or result.status != RepoStatus.GENERATED

    def test_short_high_ratio_readme_still_reaches_llm(self, tmp_db):
        """Plugin/nav list (dprint: 70% of 37 lines) must not be called a dump."""
        lines = [f"- [plug{i}](https://x.com/{i})" for i in range(26)]
        lines += [f"Prose line number {i} about the tool." for i in range(11)]
        repo = self._repo(tmp_db, "\n".join(lines), github_id=77780)
        result = heuristic_classify(repo)
        assert result is None or result.status != RepoStatus.GENERATED

    def test_missing_readme_is_not_flagged(self, tmp_db):
        repo = self._repo(tmp_db, None, github_id=77779, license=None, deps=None, size_kb=5)
        result = heuristic_classify(repo)
        assert result is None or result.status != RepoStatus.GENERATED


class TestShouldSkipLlm:
    def test_skip_dead_high_confidence(self):
        result = HeuristicResult(RepoStatus.DEAD, 1.0, ["archived"])
        assert should_skip_llm(result) is True

    def test_skip_abandoned_high_confidence(self):
        result = HeuristicResult(RepoStatus.ABANDONED, 0.8, ["signals"])
        assert should_skip_llm(result) is True

    def test_skip_generated_high_confidence(self):
        result = HeuristicResult(RepoStatus.GENERATED, 0.9, ["link dump"])
        assert should_skip_llm(result) is True

    def test_no_skip_generated_low_confidence(self):
        result = HeuristicResult(RepoStatus.GENERATED, 0.7, ["link dump"])
        assert should_skip_llm(result) is False

    def test_no_skip_unknown(self):
        result = HeuristicResult(RepoStatus.UNKNOWN, 0.0, [])
        assert should_skip_llm(result) is False

    def test_no_skip_abandoned_low_confidence(self):
        result = HeuristicResult(RepoStatus.ABANDONED, 0.7, ["signals"])
        assert should_skip_llm(result) is False

    def test_no_skip_none(self):
        assert should_skip_llm(None) is False
