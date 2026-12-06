"""Engine and database bootstrap for the cloud schema."""
from pathlib import Path
from threading import Lock

from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.engine import make_url

from app.core import settings

from .models import CloudBase

_engines: dict[str, Engine] = {}
_verified_urls: set[str] = set()
_lock = Lock()


def get_engine(database_url: str | None = None) -> Engine:
    raw_url = database_url or settings.get_database_url()
    with _lock:
        if raw_url in _engines:
            return _engines[raw_url]
        url = make_url(raw_url)
        dialect = url.get_backend_name()
        if dialect == "sqlite":
            if not url.database or url.database == ":memory:" or url.query:
                raise ValueError("Use a dedicated SQLite test file for the cloud schema")
            if Path(url.database).resolve() == settings.DB_PATH.resolve():
                raise ValueError("The cloud schema requires a separate database from the local ledger")
            engine = create_engine(url, connect_args={"check_same_thread": False}, hide_parameters=True)

            @event.listens_for(engine, "connect")
            def enable_foreign_keys(connection, _record):
                connection.execute("PRAGMA foreign_keys=ON")
        elif dialect == "postgresql":
            if url.drivername == "postgresql":
                url = url.set(drivername="postgresql+psycopg")
            engine = create_engine(url, pool_pre_ping=True, pool_size=10, max_overflow=20, hide_parameters=True)
        else:
            raise ValueError("The cloud schema requires PostgreSQL or a dedicated SQLite test file")
        _engines[raw_url] = engine
        return engine


def init_cloud_db(database_url: str | None = None) -> None:
    CloudBase.metadata.create_all(get_engine(database_url), checkfirst=True)


def verify_cloud_schema(database_url: str | None = None) -> None:
    """Refuse startup until the standalone migration reaches the shipped head."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    raw_url = database_url or settings.get_database_url()
    with _lock:
        if raw_url in _verified_urls:
            return
    config = Config(str(Path(__file__).resolve().parents[3] / "alembic.ini"))
    expected = ScriptDirectory.from_config(config).get_current_head()
    with get_engine(raw_url).connect() as connection:
        versions = (connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
                    if inspect(connection).has_table("alembic_version") else [])
    if not expected or versions != [expected]:
        raise RuntimeError("Cloud database schema is not at Alembic head. Run 'alembic upgrade head' before starting api or worker.")
    with _lock:
        _verified_urls.add(raw_url)


def dispose_engines() -> None:
    with _lock:
        for engine in _engines.values():
            engine.dispose()
        _engines.clear()
        _verified_urls.clear()
