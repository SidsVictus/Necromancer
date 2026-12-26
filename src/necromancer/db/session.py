"""Database engine, sessions and schema set-up."""
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session, sessionmaker

from necromancer.config import settings
from necromancer.db.models import Base

_is_sqlite = settings.database_url.startswith("sqlite")

engine = create_engine(
    settings.database_url,
    connect_args={"check_same_thread": False, "timeout": 120} if _is_sqlite else {},
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, class_=Session)

#: The project root: the folder that holds alembic.ini.
PROJECT_ROOT = Path(__file__).resolve().parents[3]

_schema_ready = False


def _alembic_config(connection=None):
    from alembic.config import Config

    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", str(engine.url.render_as_string(hide_password=False)).replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    if connection is not None:
        cfg.attributes["connection"] = connection
    return cfg


def init_db(bind=None) -> None:
    """Bring the database up to the newest schema.

    - An empty database gets every migration.
    - A database made before migrations existed (tables, but no
      ``alembic_version``) is stamped at the baseline, then upgraded.
    - If the migration folder is not there (an installed copy without the
      repo), the tables are created straight from the models.

    Safe to call many times; the work is done once per process.
    """
    global _schema_ready
    target = bind or engine
    if _schema_ready and bind is None:
        return

    if _is_sqlite and bind is None:
        db_file = engine.url.database
        if db_file and db_file != ":memory:":
            Path(db_file).parent.mkdir(parents=True, exist_ok=True)

    if not (PROJECT_ROOT / "alembic" / "env.py").exists():
        Base.metadata.create_all(bind=target)
        _schema_ready = bind is None
        return

    from alembic import command

    tables = set(inspect(target).get_table_names())
    cfg = _alembic_config()
    if bind is not None:
        cfg.set_main_option("sqlalchemy.url", str(bind.url.render_as_string(hide_password=False)).replace("%", "%%"))
    if "repos" in tables and "alembic_version" not in tables:
        command.stamp(cfg, "0001")
    command.upgrade(cfg, "head")
    if bind is None:
        _schema_ready = True


@contextmanager
def get_session() -> Session:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
