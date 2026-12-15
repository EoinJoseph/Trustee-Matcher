"""add archived_at to candidates

Revision ID: 4f8e2b1a93c6
Revises: c8a4b1e29d57
Create Date: 2026-05-08 18:30:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '4f8e2b1a93c6'
down_revision: Union[str, Sequence[str], None] = 'c8a4b1e29d57'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add the soft-archive timestamp to `candidates`.

    M1.1.5 — researchers need to be able to take a candidate out of
    the active rotation without permanently deleting them (they
    might come back; mistakes happen; cascade-deleting all their
    matches + feedback is destructive). Two-step archive→delete is
    the standard pattern for this in collaborative tools.

    NULL = active (default for all existing rows after migration).
    NOT NULL = archived; the value records when. The list endpoint
    filters on this; the dedicated /archive view shows only archived
    rows; the hard-delete endpoint refuses to act on a row whose
    archived_at is NULL.
    """
    with op.batch_alter_table('candidates') as batch_op:
        batch_op.add_column(sa.Column(
            'archived_at',
            sa.DateTime(timezone=True),
            nullable=True,
        ))
        batch_op.create_index(
            'ix_candidates_archived_at',
            ['archived_at'],
            unique=False,
        )


def downgrade() -> None:
    """Reverse: drop the index and column."""
    with op.batch_alter_table('candidates') as batch_op:
        batch_op.drop_index('ix_candidates_archived_at')
        batch_op.drop_column('archived_at')
