"""add shortlist_items table

Revision ID: b4c1e7d9a3f2
Revises: a9b7c2e5d418
Create Date: 2026-11-03 15:30:00.000000

Per-candidate shortlist of roles / charities the researcher intends to
put forward (redesign, 3 Nov 2026). Shared across the team, one list
per candidate. Items snapshot what the researcher saw because match
rows are rewritten on every scoring run.
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b4c1e7d9a3f2'
down_revision: Union[str, Sequence[str], None] = 'a9b7c2e5d418'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "shortlist_items",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("candidate_id", sa.String(length=64), sa.ForeignKey("candidates.id"), nullable=False),
        sa.Column("match_key", sa.String(length=500), nullable=False),
        sa.Column("match_type", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("organisation", sa.String(length=500), nullable=True),
        sa.Column("url", sa.String(length=1000), nullable=True),
        sa.Column("score", sa.Integer(), nullable=True),
        sa.Column("closing_date", sa.String(length=100), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("added_by", sa.String(length=320), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("candidate_id", "match_key", "match_type", name="uq_shortlist_candidate_key_type"),
    )
    op.create_index("ix_shortlist_items_candidate_id", "shortlist_items", ["candidate_id"])


def downgrade() -> None:
    op.drop_index("ix_shortlist_items_candidate_id", table_name="shortlist_items")
    op.drop_table("shortlist_items")
