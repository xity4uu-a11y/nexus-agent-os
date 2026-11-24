"""SQLite WAL database engine, FTS5 bootstrap, and session lifecycle management."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Generator

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from nexus.config import get_db_path


class Base(DeclarativeBase):
    """Base declarative class for all SQLAlchemy ORM models."""


_ENGINE_LOCK = threading.Lock()
_ENGINES: dict[str, Engine] = {}
_SESSION_FACTORIES: dict[str, sessionmaker[Session]] = {}


def _configure_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
    """Enforce WAL, foreign keys, and secure_delete on every SQLite connection."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA secure_delete=ON;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA busy_timeout=5000;")
    finally:
        cursor.close()


def get_engine(db_path: Path | None = None) -> Engine:
    """Return a cached SQLAlchemy engine for the target SQLite database."""
    resolved = (db_path or get_db_path()).resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    key = str(resolved)
    with _ENGINE_LOCK:
        engine = _ENGINES.get(key)
        if engine is None:
            url = f"sqlite:///{resolved.as_posix()}"
            engine = create_engine(
                url,
                connect_args={"check_same_thread": False, "timeout": 30},
                future=True,
                pool_pre_ping=True,
            )
            event.listen(engine, "connect", _configure_sqlite_pragmas)
            _ENGINES[key] = engine
            _SESSION_FACTORIES[key] = sessionmaker(
                bind=engine,
                autoflush=False,
                autocommit=False,
                expire_on_commit=False,
            )
        return engine


def get_session_factory(db_path: Path | None = None) -> sessionmaker[Session]:
    """Return a sessionmaker bound to the active SQLite engine."""
    resolved = (db_path or get_db_path()).resolve()
    get_engine(resolved)
    return _SESSION_FACTORIES[str(resolved)]


def init_db(db_path: Path | None = None) -> Engine:
    """Initialize all SQLAlchemy tables and the synchronized SQLite FTS5 virtual table."""
    # Import models so metadata is fully populated before create_all.
    import nexus.models  # noqa: F401

    engine = get_engine(db_path)
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                    memory_id UNINDEXED,
                    namespace UNINDEXED,
                    title,
                    content,
                    tags,
                    tokenize='porter unicode61'
                );
                """
            )
        )
    return engine


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped SQLAlchemy session."""
    factory = get_session_factory()
    session = factory()
    try:
        yield session
    finally:
        session.close()


@contextmanager
def session_scope(db_path: Path | None = None) -> Generator[Session, None, None]:
    """Context manager for standalone CLI/MCP/worker database sessions."""
    factory = get_session_factory(db_path)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def checkpoint_and_vacuum(db_path: Path | None = None) -> None:
    """Truncate WAL and VACUUM outside transactions to purge overwritten pages."""
    resolved = (db_path or get_db_path()).resolve()
    if not resolved.exists():
        return
    # Close pooled idle connections briefly so VACUUM acquires an exclusive lock cleanly.
    with _ENGINE_LOCK:
        engine = _ENGINES.get(str(resolved))
        if engine is not None:
            engine.dispose()

    conn = sqlite3.connect(str(resolved), isolation_level=None, timeout=30.0)
    try:
        conn.execute("PRAGMA secure_delete=ON;")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        conn.execute("VACUUM;")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
    finally:
        conn.close()


def dispose_engine(db_path: Path) -> None:
    """Dispose and evict a single database path engine without affecting other open DBs."""
    key = str(db_path.resolve())
    with _ENGINE_LOCK:
        engine = _ENGINES.pop(key, None)
        _SESSION_FACTORIES.pop(key, None)
        if engine is not None:
            engine.dispose()


def reset_engines() -> None:
    """Dispose and clear all cached engines (used cleanly between isolated test suites)."""
    with _ENGINE_LOCK:
        for engine in _ENGINES.values():
            engine.dispose()
        _ENGINES.clear()
        _SESSION_FACTORIES.clear()
