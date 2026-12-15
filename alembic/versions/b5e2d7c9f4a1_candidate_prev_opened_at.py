"""candidate prev_opened_at (new close match badges)

Revision ID: b5e2d7c9f4a1
Revises: a8f3c1d6e2b9
Create Date: 2026-11-27 15:00:00.000000

The open before the current one, so the candidate page can badge roles
scoring 80%+ found since the researcher last looked
(app/core/new_matches.py).
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "b5e2d7c9f4a1"
down_revision: Union[str, Sequence[str], None] = "a8f3c1d6e2b9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("candidates", sa.Column("prev_opened_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("candidates", "prev_opened_at")
