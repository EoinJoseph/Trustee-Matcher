"""add owner_email to organisations and candidates

Revision ID: c7d2e8f4a1b6
Revises: b4c1e7d9a3f2
Create Date: 2026-11-04 12:00:00.000000

Per-researcher workspaces (4 Nov 2026): each researcher sees only the
organisations and candidates they own; admins see everything. Existing
rows stay NULL (shared) until `backend/app/scripts/assign_owner.py`
gives them an owner.
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "c7d2e8f4a1b6"
down_revision: Union[str, Sequence[str], None] = "b4c1e7d9a3f2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    for table in ("organisations", "candidates"):
        op.add_column(table, sa.Column("owner_email", sa.String(length=320), nullable=True))
        op.create_index(f"ix_{table}_owner_email", table, ["owner_email"])


def downgrade() -> None:
    for table in ("candidates", "organisations"):
        op.drop_index(f"ix_{table}_owner_email", table_name=table)
        op.drop_column(table, "owner_email")
