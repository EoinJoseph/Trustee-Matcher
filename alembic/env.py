"""
Alembic migrations runner.

Wires Alembic up to the project's settings and metadata so:

- The DB URL comes from `settings.database_url` (one source of truth
  with the live app, including the postgres:// → postgresql+psycopg
  normalisation).
- Autogenerate sees the live `Base.metadata` so future migrations
  pick up new models without us hand-editing alembic config.

Run from the project root:

    alembic upgrade head                                         # apply migrations
    alembic revision --autogenerate -m "add foo column"          # generate one
    alembic downgrade -1                                         # roll back one

Backend tests don't touch alembic — they bypass migrations and use
`Base.metadata.create_all()` for speed.
"""

import sys
from logging.config import fileConfig
from pathlib import Path

from sqlalchemy import pool

from alembic import context

# Make the backend package importable when alembic is invoked from
# the project root. Without this the `from app.core.config ...`
# import below fails because `backend/` isn't on sys.path.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT / "backend"))

from app.core.config import settings  # noqa: E402
from app.db import _normalise_url, get_engine  # noqa: E402
from app.db.models import Base  # noqa: E402

config = context.config

# Override the .ini file's hardcoded sqlalchemy.url with the value
# from our settings — same source the live app reads.
config.set_main_option("sqlalchemy.url", _normalise_url(settings.database_url))

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Generate SQL without connecting (for ops review / dry-runs)."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Apply migrations against a live connection."""
    # Use the same engine the live app uses so connection args
    # (sqlite check_same_thread, etc.) are consistent.
    connectable = get_engine()
    # NullPool: alembic does its own connection management; we don't
    # want the engine pool holding connections after migrations finish.
    connectable.dispose()
    connectable = connectable.execution_options(poolclass=pool.NullPool)

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
