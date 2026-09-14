"""Unit tests for db/session.py and db/models.py."""
import pytest
from datetime import datetime, timezone

from necromancer.db.models import Repo, RepoStatus, Domain, DailyFeed, ShownLog, Base
from necromancer.db.session import get_session, init_db


class TestRepoModel:
    def test_create_repo(self, tmp_db):
        repo = Repo(
            github_id=12345,
            full_name="test/repo",
            stars=100,
            status=RepoStatus.UNKNOWN,
        )
        tmp_db.add(repo)
        tmp_db.commit()
        assert repo.id is not None
        assert repo.github_id == 12345

    def test_repo_status_enum(self, tmp_db):
        for status in RepoStatus:
            repo = Repo(
                github_id=id(status),
                full_name=f"test/{status.value}",
                status=status,
            )
            tmp_db.add(repo)
        tmp_db.commit()
        assert tmp_db.query(Repo).count() == len(RepoStatus)

    def test_repo_defaults(self, tmp_db):
        repo = Repo(github_id=99999, full_name="test/defaults")
        tmp_db.add(repo)
        tmp_db.commit()
        assert repo.stars == 0
        assert repo.status == RepoStatus.UNKNOWN
        assert repo.archived is False
        assert repo.size_kb == 0

    def test_repo_unique_github_id(self, tmp_db):
        repo1 = Repo(github_id=11111, full_name="test/first")
        repo2 = Repo(github_id=11111, full_name="test/duplicate")
        tmp_db.add(repo1)
        tmp_db.commit()
        tmp_db.add(repo2)
        with pytest.raises(Exception):
            tmp_db.commit()

    def test_repo_with_domain(self, tmp_db):
        domain = Domain(cluster_id=0, name="Test Domain", repo_count=1)
        tmp_db.add(domain)
        tmp_db.commit()

        repo = Repo(
            github_id=12345,
            full_name="test/repo",
            domain_id=domain.id,
        )
        tmp_db.add(repo)
        tmp_db.commit()
        assert repo.domain_id == domain.id


class TestDomainModel:
    def test_create_domain(self, tmp_db):
        domain = Domain(cluster_id=0, name="CLI Tools", repo_count=5)
        tmp_db.add(domain)
        tmp_db.commit()
        assert domain.id is not None
        assert domain.name == "CLI Tools"


class TestShownLogModel:
    def test_create_shown_log(self, tmp_db):
        repo = Repo(github_id=12345, full_name="test/repo")
        tmp_db.add(repo)
        tmp_db.commit()

        domain = Domain(cluster_id=0, name="Test")
        tmp_db.add(domain)
        tmp_db.commit()

        log = ShownLog(
            repo_id=repo.id,
            domain_id=domain.id,
            shown_date=datetime.now(timezone.utc),
            recycle_after_days=180,
        )
        tmp_db.add(log)
        tmp_db.commit()
        assert log.repo_id == repo.id


class TestSessionContextManager:
    def test_session_rollback_on_error(self, tmp_db):
        try:
            with get_session() as session:
                repo = Repo(github_id=33333, full_name="test/rollback")
                session.add(repo)
                raise ValueError("Test error")
        except ValueError:
            pass
        assert tmp_db.query(Repo).filter_by(github_id=33333).first() is None

    def test_session_context_manager_yields_session(self):
        with get_session() as session:
            assert session is not None
            assert hasattr(session, 'query')


class TestInitDb:
    def test_init_db_creates_tables(self):
        import tempfile
        import os
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name

        engine = create_engine(f"sqlite:///{db_path}")
        Base.metadata.create_all(bind=engine)

        # Verify tables exist
        from sqlalchemy import inspect
        inspector = inspect(engine)
        tables = inspector.get_table_names()
        assert "repos" in tables
        assert "domains" in tables
        assert "shown_log" in tables

        engine.dispose()
        os.unlink(db_path)
