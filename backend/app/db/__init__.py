"""
Database engine + session lifecycle.

One SQLAlchemy `Engine` per process, sessions per request via the
`get_db` FastAPI dependency. The engine is created lazily on first
use so importing this module doesn't immediately try to talk to the
database — useful for tests that patch settings before any DB
access, and for `alembic upgrade head` which uses its own engine.

Schema lives in `models.py`. Migrations live in `alembic/`.
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings


def _normalise_url(url: str) -> str:
    """Turn Fly's `postgres://` URL into the `postgresql+psycopg://`
    form SQLAlchemy expects.

    Fly Postgres exposes DATABASE_URL with the bare `postgres://`
    scheme. SQLAlchemy 2.x dropped the `postgres://` alias for
    `postgresql://` and we want to use the psycopg 3 driver
    explicitly. Normalising here is cheaper than asking ops to
    remember the right form when wiring up the secret.
    """
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://"):]
    if url.startswith("postgresql://") and "+" not in url.split("://", 1)[0]:
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    """Lazy singleton — returns the process-wide SQLAlchemy engine."""
    global _engine
    if _engine is None:
        url = _normalise_url(settings.database_url)
        # SQLite needs `check_same_thread=False` so FastAPI's threadpool
        # can hand a connection between worker threads. Postgres has
        # no equivalent constraint.
        connect_args: dict = {}
        if url.startswith("sqlite"):
            connect_args["check_same_thread"] = False
        _engine = create_engine(url, connect_args=connect_args, future=True)

        # SQLite ships with FK enforcement OFF by default; modern
        # versions support `PRAGMA foreign_keys = ON` per-connection
        # to opt in. We enable it on every new connection so dev/test
        # match production semantics — Fly Postgres always enforces
        # FKs, and we'd rather catch a constraint violation locally
        # than have it surface in production. Without this PRAGMA the
        # `match_feedback.match_id` ON DELETE SET NULL behaviour
        # added in M1.1 phase 5c silently does nothing on SQLite.
        if url.startswith("sqlite"):
            @event.listens_for(_engine, "connect")
            def _sqlite_enable_foreign_keys(dbapi_conn, _conn_record):
                cursor = dbapi_conn.cursor()
                cursor.execute("PRAGMA foreign_keys = ON")
                cursor.close()

    return _engine


def get_sessionmaker() -> sessionmaker[Session]:
    """Lazy singleton — sessionmaker bound to the engine."""
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(
            bind=get_engine(),
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
    return _SessionLocal


def get_db() -> Iterator[Session]:
    """FastAPI dependency: yield a session, close on request exit.

    Use as `db: Session = Depends(get_db)` in route handlers.
    """
    SessionLocal = get_sessionmaker()
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def reset_engine_for_tests() -> None:
    """Clear cached engine + sessionmaker.

    Tests that override settings.database_url need this so the next
    `get_engine()` call rebuilds against the new URL. Production code
    should never call this.
    """
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None
