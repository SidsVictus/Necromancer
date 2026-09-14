"""Unit tests for heuristic_filter.py (Section 2)."""
import pytest
from necromancer.utils.heuristic_filter import (
    heuristic_classify,
    should_skip_llm,
    _contains_deprecation_notice,
    _contains_wip_markers,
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


class TestWipMarkers:
    def test_wip_in_readme(self):
        assert _contains_wip_markers("This is a work in progress project")
        assert _contains_wip_markers("TODO: implement feature X")
        assert _contains_wip_markers("Under construction")
        assert _contains_wip_markers("Alpha version - not ready")

    def test_no_wip_markers(self):
        assert not _contains_wip_markers("A stable, production-ready library")
        assert not _contains_wip_markers(None)
        assert not _contains_wip_markers("")


class TestSoftSignals:
    def test_no_readme_no_license_no_deps_is_abandoned(self, tmp_db):
        """3 signals → ABANDONED (Section 2)."""
        repo = Repo(
            github_id=22222,
            full_name="test/bare",
            description="Bare repo",
            stars=10,
            readme=None,
            license=None,
            deps=None,
            size_kb=100,
            status=RepoStatus.UNKNOWN,
        )
        tmp_db.add(repo)
        tmp_db.commit()
        result = heuristic_classify(repo)
        assert result is not None
        assert result.status == RepoStatus.ABANDONED
        assert result.confidence == 0.7
        assert len(result.reasons) >= 3

    def test_two_signals_returns_none(self, tmp_db):
        """2 signals → inconclusive (pass to LLM)."""
        repo = Repo(
            github_id=33333,
            full_name="test/two_signals",
            description="Two signals",
            stars=50,
            readme="A decent readme with more than 100 characters. " * 3,
            license=None,
            deps=None,
            size_kb=100,
            status=RepoStatus.UNKNOWN,
        )
        tmp_db.add(repo)
        tmp_db.commit()
        result = heuristic_classify(repo)
        assert result is None

    def test_one_signal_returns_none(self, tmp_db):
        """1 signal → inconclusive."""
        repo = Repo(
            github_id=44444,
            full_name="test/one_signal",
            description="One signal",
            stars=50,
            readme="A decent readme with more than 100 characters. " * 3,
            license="MIT",
            deps='{"pkg": "1.0"}',
            size_kb=100,
            status=RepoStatus.UNKNOWN,
        )
        tmp_db.add(repo)
        tmp_db.commit()
        result = heuristic_classify(repo)
        assert result is None

    def test_no_signals_returns_none(self, healthy_repo):
        """0 signals → inconclusive."""
        result = heuristic_classify(healthy_repo)
        assert result is None

    def test_tiny_repo_signal(self, tmp_db):
        """Tiny repo adds a signal."""
        repo = Repo(
            github_id=55555,
            full_name="test/tiny",
            description="Tiny",
            stars=1,
            readme="A" * 150,
            license=None,
            deps=None,
            size_kb=SMALL_REPO_THRESHOLD - 1,
            status=RepoStatus.UNKNOWN,
        )
        tmp_db.add(repo)
        tmp_db.commit()
        result = heuristic_classify(repo)
        # Should have at least 3 signals (no license, no deps, tiny)
        assert result is not None
        assert result.status == RepoStatus.ABANDONED


class TestShouldSkipLlm:
    def test_skip_dead_high_confidence(self):
        result = HeuristicResult(RepoStatus.DEAD, 1.0, ["archived"])
        assert should_skip_llm(result) is True

    def test_skip_abandoned_high_confidence(self):
        result = HeuristicResult(RepoStatus.ABANDONED, 0.8, ["signals"])
        assert should_skip_llm(result) is True

    def test_no_skip_unknown(self):
        result = HeuristicResult(RepoStatus.UNKNOWN, 0.0, [])
        assert should_skip_llm(result) is False

    def test_no_skip_abandoned_low_confidence(self):
        result = HeuristicResult(RepoStatus.ABANDONED, 0.7, ["signals"])
        assert should_skip_llm(result) is False

    def test_no_skip_none(self):
        assert should_skip_llm(None) is False
