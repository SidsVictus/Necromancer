"""Shared test fixtures for Necromancer."""
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, AsyncMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from necromancer.db.models import Base, Repo, RepoStatus


@pytest.fixture
def tmp_db():
    """Create a temporary SQLite database for testing."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name

    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    session = SessionLocal()
    yield session
    session.close()
    engine.dispose()
    os.unlink(db_path)


@pytest.fixture
def sample_repo(tmp_db):
    """Create a sample Repo object for testing."""
    repo = Repo(
        github_id=12345,
        full_name="test/repo",
        description="A test repository",
        stars=100,
        language="Python",
        topics='["test", "python"]',
        pushed_at=datetime(2024, 6, 15, tzinfo=timezone.utc),
        created_at=datetime(2023, 1, 1, tzinfo=timezone.utc),
        license="MIT",
        size_kb=500,
        default_branch="main",
        archived=False,
        readme="# Test Repo\n\n## Installation\n\npip install test\n\n## Usage\n\nimport test",
        deps='{"requirements.txt": {"dependencies": {"pytest": ">=8.0"}}}',
        status=RepoStatus.UNKNOWN,
    )
    tmp_db.add(repo)
    tmp_db.commit()
    return repo


@pytest.fixture
def archived_repo(tmp_db):
    """Create an archived repo (should be DEAD)."""
    repo = Repo(
        github_id=99999,
        full_name="test/archived",
        description="Archived repo",
        stars=50,
        language="Python",
        archived=True,
        readme="# Archived",
        status=RepoStatus.UNKNOWN,
    )
    tmp_db.add(repo)
    tmp_db.commit()
    return repo


@pytest.fixture
def deprecated_repo(tmp_db):
    """Create a repo with deprecation notice (should be DEAD)."""
    repo = Repo(
        github_id=88888,
        full_name="test/deprecated",
        description="This project is deprecated",
        stars=200,
        language="JavaScript",
        readme="**This project is deprecated.** Use new-lib instead.\n\n# Old Lib",
        status=RepoStatus.UNKNOWN,
    )
    tmp_db.add(repo)
    tmp_db.commit()
    return repo


@pytest.fixture
def healthy_repo(tmp_db):
    """Create a healthy repo (should be UNKNOWN → LLM decides)."""
    repo = Repo(
        github_id=77777,
        full_name="test/healthy",
        description="A healthy project",
        topics='["cli", "csv"]',
        stars=500,
        language="Go",
        readme="# Healthy Project\n\n## Installation\n\ngo get\n\n## Usage\n\nRun it",
        deps='{"go.mod": {"dependencies": {"github.com/pkg/errors": "v0.9.0"}}}',
        license="Apache-2.0",
        size_kb=1000,
        status=RepoStatus.UNKNOWN,
    )
    tmp_db.add(repo)
    tmp_db.commit()
    return repo


@pytest.fixture
def wip_repo(tmp_db):
    """Create a WIP repo (should be ABANDONED if 3+ signals)."""
    repo = Repo(
        github_id=66666,
        full_name="test/wip",
        description="Work in progress",
        stars=5,
        language="Python",
        readme="Work in progress\n\nTODO: finish this",
        size_kb=10,
        status=RepoStatus.UNKNOWN,
    )
    tmp_db.add(repo)
    tmp_db.commit()
    return repo


@pytest.fixture
def eval_fixtures():
    """Load the 50-repo eval fixture."""
    fixture_path = Path(__file__).parent / "fixtures" / "eval_repos.json"
    with open(fixture_path) as f:
        return json.load(f)


@pytest.fixture
def mock_llm_provider():
    """Mock LLM provider for testing without API calls."""
    provider = MagicMock()
    provider.classify = AsyncMock(return_value={
        "eligibility": "ELIGIBLE",
        "sub_status": "COMPLETE",
        "reason": "Healthy project with clear install instructions"
    })
    provider.classify_batch = AsyncMock(return_value=[
        {"repo_id": 0, "eligibility": "ELIGIBLE", "sub_status": "COMPLETE", "reason": "Test"},
        {"repo_id": 1, "eligibility": "INELIGIBLE", "sub_status": "ABANDONED", "reason": "Test"},
    ])
    provider.close = AsyncMock()
    return provider
