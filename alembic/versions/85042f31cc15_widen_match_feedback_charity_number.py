"""widen match_feedback.charity_number from 32 to 500 chars

Revision ID: 85042f31cc15
Revises: 53e9d6a94f54
Create Date: 2026-05-03 23:30:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '85042f31cc15'
down_revision: Union[str, Sequence[str], None] = '53e9d6a94f54'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Widen charity_number from VARCHAR(32) to VARCHAR(500).

    The original 32-char width fit Charity Commission numbers fine but
    is too short for advertised match identities, which use the role's
    URL since the advertised CSV doesn't carry a charity number. URLs
    blow past 32 chars trivially.

    Uses batch_alter_table so the migration works on SQLite (which
    doesn't support ALTER COLUMN natively — Alembic's batch op
    rewrites the table) as well as Postgres.
    """
    with op.batch_alter_table("match_feedback") as batch_op:
        batch_op.alter_column(
            "charity_number",
            existing_type=sa.String(length=32),
            type_=sa.String(length=500),
            existing_nullable=False,
        )


def downgrade() -> None:
    """Narrow back to VARCHAR(32). Will fail if any row has a
    charity_number > 32 chars (i.e. an advertised role URL was rated).
    Acceptable trade-off — downgrade is rare and the failure is loud.
    """
    with op.batch_alter_table("match_feedback") as batch_op:
        batch_op.alter_column(
            "charity_number",
            existing_type=sa.String(length=500),
            type_=sa.String(length=32),
            existing_nullable=False,
        )
