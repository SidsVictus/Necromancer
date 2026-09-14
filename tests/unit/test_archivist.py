"""Unit tests for archivist.py (Sections 3-4)."""
import json
import pytest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from necromancer.agents.archivist import (
    Archivist,
    ArchivistResult,
    GroqProvider,
    LLMProvider,
    ARCHIVIST_PROMPT,
    BATCH_PROMPT_HEADER,
    get_archivist,
)
from necromancer.db.models import Repo, RepoStatus


class TestParseResult:
    def setup_method(self):
        self.archivist = Archivist(mock_llm_provider())

    def test_parse_eligible_complete(self):
        result = self.archivist._parse_result({
            "eligibility": "ELIGIBLE",
            "sub_status": "COMPLETE",
            "reason": "Finished tool"
        })
        assert result.status == RepoStatus.COMPLETE
        assert "Finished tool" in result.reason

    def test_parse_eligible_maintained(self):
        result = self.archivist._parse_result({
            "eligibility": "ELIGIBLE",
            "sub_status": "MAINTAINED",
            "reason": "Active"
        })
        assert result.status == RepoStatus.MAINTAINED

    def test_parse_ineligible_abandoned(self):
        result = self.archivist._parse_result({
            "eligibility": "INELIGIBLE",
            "sub_status": "ABANDONED",
            "reason": "Half-built"
        })
        assert result.status == RepoStatus.ABANDONED

    def test_parse_ineligible_dead(self):
        result = self.archivist._parse_result({
            "eligibility": "INELIGIBLE",
            "sub_status": "DEAD",
            "reason": "Empty"
        })
        assert result.status == RepoStatus.DEAD

    def test_parse_unknown_status(self):
        result = self.archivist._parse_result({"status": "UNKNOWN"})
        assert result.status == RepoStatus.UNKNOWN

    def test_parse_legacy_status_field(self):
        result = self.archivist._parse_result({
            "status": "ELIGIBLE",
            "sub_status": "COMPLETE",
            "reason": "Legacy format"
        })
        assert result.status == RepoStatus.COMPLETE


class TestBuildBatchPrompt:
    def setup_method(self):
        self.archivist = Archivist(mock_llm_provider())

    def test_batch_prompt_header(self):
        prompt = self.archivist._build_batch_prompt([])
        assert "BATCH" in prompt or "batch" in prompt.lower() or "JSON ARRAY" in prompt

    def test_batch_prompt_includes_repos(self, sample_repo, healthy_repo):
        prompt = self.archivist._build_batch_prompt([sample_repo, healthy_repo])
        assert "test/repo" in prompt
        assert "test/healthy" in prompt

    def test_batch_prompt_truncates_readme(self, tmp_db):
        repo = Repo(
            github_id=11111,
            full_name="test/long",
            description="Long readme",
            stars=10,
            readme="x" * 5000,
            status=RepoStatus.UNKNOWN,
        )
        tmp_db.add(repo)
        tmp_db.commit()
        prompt = self.archivist._build_batch_prompt([repo])
        assert "..." in prompt


class TestClassify:
    def setup_method(self):
        self.provider = MagicMock()
        self.provider.classify = AsyncMock(return_value={
            "eligibility": "ELIGIBLE",
            "sub_status": "COMPLETE",
            "reason": "Healthy project"
        })
        self.archivist = Archivist(self.provider)

    @pytest.mark.asyncio
    async def test_classify_calls_llm_for_unknown(self, healthy_repo):
        result = await self.archivist.classify(healthy_repo)
        assert result.status == RepoStatus.COMPLETE
        self.provider.classify.assert_called_once()

    @pytest.mark.asyncio
    async def test_classify_skips_llm_for_archived(self, archived_repo):
        result = await self.archivist.classify(archived_repo)
        assert result.status == RepoStatus.DEAD
        self.provider.classify.assert_not_called()

    @pytest.mark.asyncio
    async def test_classify_handles_llm_error(self, healthy_repo):
        self.provider.classify = AsyncMock(side_effect=Exception("API error"))
        result = await self.archivist.classify(healthy_repo)
        assert result.status == RepoStatus.UNKNOWN
        assert "LLM classification failed" in result.reason


class TestClassifyBatch:
    def setup_method(self):
        self.provider = MagicMock()
        self.provider.classify_batch = AsyncMock(return_value=[
            {"repo_id": 0, "eligibility": "ELIGIBLE", "sub_status": "COMPLETE", "reason": "Good"},
            {"repo_id": 1, "eligibility": "INELIGIBLE", "sub_status": "ABANDONED", "reason": "Bad"},
        ])
        self.archivist = Archivist(self.provider)

    @pytest.mark.asyncio
    async def test_batch_returns_results(self, healthy_repo, wip_repo):
        results = await self.archivist.classify_batch([healthy_repo, wip_repo])
        assert len(results) >= 1  # At least one result

    @pytest.mark.asyncio
    async def test_batch_empty_list(self):
        results = await self.archivist.classify_batch([])
        assert results == []

    @pytest.mark.asyncio
    async def test_batch_handles_llm_error(self, healthy_repo):
        self.provider.classify_batch = AsyncMock(side_effect=Exception("Batch error"))
        results = await self.archivist.classify_batch([healthy_repo])
        assert any(r.status == RepoStatus.UNKNOWN for r in results)


class TestFormatPrompt:
    def setup_method(self):
        self.archivist = Archivist(mock_llm_provider())

    def test_format_includes_readme(self, sample_repo):
        prompt = self.archivist._format_prompt(sample_repo)
        assert "Test Repo" in prompt

    def test_format_truncates_long_readme(self, tmp_db):
        repo = Repo(
            github_id=11111,
            full_name="test/long",
            description="Long",
            stars=10,
            readme="x" * 8000,
            status=RepoStatus.UNKNOWN,
        )
        tmp_db.add(repo)
        tmp_db.commit()
        prompt = self.archivist._format_prompt(repo)
        assert "..." in prompt

    def test_format_includes_deps(self, sample_repo):
        prompt = self.archivist._format_prompt(sample_repo)
        assert "pytest" in prompt

    def test_format_no_deps(self, tmp_db):
        repo = Repo(
            github_id=11111,
            full_name="test/nodeps",
            description="No deps",
            stars=10,
            readme="Test",
            deps=None,
            status=RepoStatus.UNKNOWN,
        )
        tmp_db.add(repo)
        tmp_db.commit()
        prompt = self.archivist._format_prompt(repo)
        assert "None" in prompt


def mock_llm_provider():
    provider = MagicMock(spec=LLMProvider)
    provider.classify = AsyncMock(return_value={
        "eligibility": "ELIGIBLE",
        "sub_status": "COMPLETE",
        "reason": "Test"
    })
    provider.classify_batch = AsyncMock(return_value=[
        {"repo_id": 0, "eligibility": "ELIGIBLE", "sub_status": "COMPLETE", "reason": "Test"}
    ])
    provider.close = AsyncMock()
    return provider
