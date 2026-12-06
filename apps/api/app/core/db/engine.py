"""Engine and database bootstrap for the cloud schema."""
from pathlib import Path
from threading import Lock

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url

from app.core import settings

from .models import CloudBase

_engines: dict[str, Engine] = {}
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


def dispose_engines() -> None:
    with _lock:
        for engine in _engines.values():
            engine.dispose()
        _engines.clear()
