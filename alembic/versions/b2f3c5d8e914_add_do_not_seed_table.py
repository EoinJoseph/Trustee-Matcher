"""add do_not_seed table

Revision ID: b2f3c5d8e914
Revises: a4c7d92b8e15
Create Date: 2026-05-19 20:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b2f3c5d8e914'
down_revision: Union[str, Sequence[str], None] = 'a4c7d92b8e15'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Tombstone table — see `app.db.models.DoNotSeed` for the full
    docstring.

    Background: 19 May 2026 — Eoin hard-deleted Robin, then
    redeployed the backend. Lifespan-hook seed inserts canonical
    *_BRIEF candidates if no row exists for their id. Robin
    reappeared. This table fixes that by recording the IDs of
    candidates that have been explicitly hard-deleted, so the seed
    upsert can skip them.
    """
    op.create_table(
        "do_not_seed",
        sa.Column("candidate_id", sa.String(64), primary_key=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("deleted_by", sa.String(320), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("do_not_seed")
