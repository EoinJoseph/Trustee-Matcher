"""
Shared pytest fixtures.

Tests run with `backend/app/matcher/` on the python path (configured
in pyproject.toml's [tool.pytest.ini_options]) so test modules can
`from scraper_utils import ...` directly without any path manipulation.

A handful of saved HTML samples in `outputs/` are used for parser
tests — the path helper below resolves them relative to the project
root regardless of where pytest is invoked from.
"""

import os
from pathlib import Path

# conftest.py at backend/tests/conftest.py → parent.parent.parent = project root
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
OUTPUTS_DIR = PROJECT_ROOT / "outputs"


# -----------------------------------------------------------
# Test environment variables
# -----------------------------------------------------------
# `app.core.config` reads these at import time and raises if any required
# var is missing. Tests should never require a real .env file or hit real
# external services, so we set safe placeholder values BEFORE any backend
# module gets imported.
#
# Order matters: this block runs when pytest collects tests (because
# conftest.py is loaded first). Setting via os.environ.setdefault means
# we don't clobber values a developer has set deliberately (e.g. for an
# integration test).

os.environ.setdefault("ANTHROPIC_API_KEY", "test-anthropic-key")
# Never let tests start the 05:00 daily refresh thread.
os.environ.setdefault("DAILY_REFRESH_ENABLED", "0")
os.environ.setdefault("REGISTER_REFRESH_ENABLED", "0")
os.environ.setdefault("RESEND_API_KEY", "test-resend-key")
os.environ.setdefault("MAGIC_LINK_SECRET", "test-secret-do-not-use-in-production")
os.environ.setdefault("ALLOWED_EMAIL_DOMAIN", "trustees-unlimited.co.uk")
os.environ.setdefault("APP_URL", "http://localhost:3000")

# Tests use a private SQLite file in a dedicated test directory.
# Anchoring to the project root via `PROJECT_ROOT` (computed above)
# means the path resolves the same regardless of which directory
# pytest was invoked from. Creating the directory at import time
# matters for CI: `outputs/` is gitignored, so a fresh GitHub
# Actions checkout has no such folder — SQLite would otherwise
# fail with "unable to open database file" when the engine
# tried to create the .db inside a missing parent.
_TEST_DB_DIR = PROJECT_ROOT / "outputs"
_TEST_DB_DIR.mkdir(parents=True, exist_ok=True)
_TEST_DB_PATH = _TEST_DB_DIR / "trustee_matcher_test.db"
os.environ.setdefault(
    "DATABASE_URL",
    f"sqlite:///{_TEST_DB_PATH.as_posix()}",
)


# -----------------------------------------------------------
# Database fixtures
# -----------------------------------------------------------
# Tests that need DB access opt in via the `db_session` or `client_with_db`
# fixtures. Tests that don't (auth tokens, parser, scrapers) ignore
# this and run unchanged.

import pytest  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _ensure_schema_exists():
    """Make sure every table in `Base.metadata` exists in the test
    DB at least once before any test runs.

    Why: some tests don't opt into the per-test `db_session` fixture
    (auth-token tests, parser tests) but the routes they exercise
    can still need the DB — e.g. /api/auth/verify reads from
    `consumed_magic_links` for replay protection. Without this
    autouse, a freshly-created test DB has no tables and those
    tests crash with "no such table".

    Idempotent — `create_all` is a no-op on tables that already
    exist. New tables added later in development are picked up
    automatically.
    """
    from app.db import get_engine
    from app.db.models import Base
    Base.metadata.create_all(get_engine())


@pytest.fixture(autouse=True)
def _reset_auth_rate_limiter():
    """Clear the in-memory rate-limit windows between tests so a
    rate-limited test doesn't bleed state into the next one.

    The rate limiter lives in app.core.auth_guards and uses
    module-level dicts. Test isolation requires resetting them.
    """
    try:
        from app.core.auth_guards import _reset_rate_state_for_tests
        _reset_rate_state_for_tests()
    except ImportError:
        # Module not built yet during a partial-import test run —
        # nothing to reset.
        pass
    yield


@pytest.fixture()
def db_session():
    """Yield a clean SQLAlchemy session against an isolated test DB.

    Drops + recreates the schema between tests so each one starts
    from a known state. Faster than running alembic migrations and
    keeps the schema in sync with `Base.metadata`.
    """
    from app.db import get_engine, get_sessionmaker, reset_engine_for_tests
    from app.db.models import Base

    reset_engine_for_tests()  # pick up DATABASE_URL the test file may have monkeypatched
    engine = get_engine()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)

    SessionLocal = get_sessionmaker()
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def sample_html(name: str) -> str:
    """Read a saved HTML sample from outputs/ for parser tests.

    Saved samples are produced by the explore_*.py discovery scripts
    and committed-by-output (gitignored, but each developer has them
    after running discovery once). If a sample is missing, the test
    is skipped rather than failing — this avoids CI flakiness when
    a fresh clone hasn't run discovery yet.
    """
    path = OUTPUTS_DIR / name
    if not path.exists():
        import pytest
        pytest.skip(f"Sample {name} not present (run explore script to generate)")
    return path.read_text(encoding="utf-8")
