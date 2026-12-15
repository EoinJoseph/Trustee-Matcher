"""add match_id FK to match_feedback

Revision ID: c8a4b1e29d57
Revises: 73f3d1d3bd16
Create Date: 2026-05-08 17:30:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c8a4b1e29d57'
down_revision: Union[str, Sequence[str], None] = '73f3d1d3bd16'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """M1.1 phase 5c — soft-link `match_feedback` rows to `matches.id`.

    Until phase 5b, match_feedback identified the rated match purely
    by its (candidate_id, charity_number, match_type) string triple
    because there were no `matches` rows to point at. Phase 5a/b
    moved match rows into the DB; this migration adds the proper
    integer FK alongside the existing string keys.

    Design notes:

    - The new column is `match_id` and is NULLABLE. New feedback
      writes populate it by looking up the matching `Match` row;
      legacy rows from the M1.0 / M1.1 phase 1-4 era stay NULL.
    - `ON DELETE SET NULL` so when the matcher re-runs and deletes
      the previous run's `Match` rows, feedback rows lose the FK
      but otherwise survive intact (the string fields remain
      authoritative for those rows). Without SET NULL we'd either
      cascade-delete real researcher feedback (unacceptable) or
      block the re-run's delete (worse).
    - Indexed for query speed once the API starts joining on it.

    SQLite can't add a FK constraint via plain ALTER TABLE, so we
    use batch_alter_table which transparently recreates the table.
    Postgres on Fly handles ALTER TABLE ADD COLUMN ... REFERENCES
    natively; the same batch op is a no-op overhead there.
    """
    with op.batch_alter_table('match_feedback') as batch_op:
        batch_op.add_column(sa.Column(
            'match_id', sa.Integer(), nullable=True,
        ))
        batch_op.create_foreign_key(
            'fk_match_feedback_match_id',
            'matches',
            ['match_id'],
            ['id'],
            ondelete='SET NULL',
        )
        batch_op.create_index(
            'ix_match_feedback_match_id',
            ['match_id'],
            unique=False,
        )


def downgrade() -> None:
    """Reverse: drop the FK index, FK constraint, and column."""
    with op.batch_alter_table('match_feedback') as batch_op:
        batch_op.drop_index('ix_match_feedback_match_id')
        batch_op.drop_constraint(
            'fk_match_feedback_match_id', type_='foreignkey',
        )
        batch_op.drop_column('match_id')
