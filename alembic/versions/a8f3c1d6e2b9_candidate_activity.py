"""candidate activity: last_opened_at and archived_reason

Revision ID: a8f3c1d6e2b9
Revises: c7d2e8f4a1b6
Create Date: 2026-11-27 14:00:00.000000

Candidates nobody opens for 7 days stop being re-scored by the daily
refresh; after 14 days they're auto-archived (archived_reason
"inactive"). Existing candidates start the clock today, so nobody is
archived the morning after this ships.
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "a8f3c1d6e2b9"
down_revision: Union[str, Sequence[str], None] = "c7d2e8f4a1b6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("candidates", sa.Column("last_opened_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("candidates", sa.Column("archived_reason", sa.String(length=32), nullable=True))
    op.execute("UPDATE candidates SET last_opened_at = CURRENT_TIMESTAMP")


def downgrade() -> None:
    op.drop_column("candidates", "archived_reason")
    op.drop_column("candidates", "last_opened_at")
