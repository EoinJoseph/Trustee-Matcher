"""add general_feedback table

Revision ID: a9b7c2e5d418
Revises: f1a5c8d3b297
Create Date: 2026-06-02 09:00:00.000000

General-purpose feedback inbox — distinct from `match_feedback`
(per-match thumbs) and `source_recommendations` (source suggestions
from the Sources panel). This is the catch-all channel for bugs,
feature requests, surprises, anything that doesn't fit the two
narrower surfaces. Powers the floating "Send feedback" button on
every page + the admin inbox at /admin/feedback.

Lifecycle:
  status='new'      → freshly submitted, shows up in admin badge
  status='actioned' → admin marked it done, drops out of the
                       default admin view

Hard delete supported via admin DELETE endpoint for spam / accidents.
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a9b7c2e5d418'
down_revision: Union[str, Sequence[str], None] = 'f1a5c8d3b297'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "general_feedback",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_email", sa.String(320), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("page_url", sa.String(500), nullable=True),
        sa.Column(
            "candidate_id",
            sa.String(64),
            sa.ForeignKey("candidates.id", ondelete="SET NULL"),
            nullable=True,
        ),
        # 'new' | 'actioned'. Stored as a plain string for migration
        # simplicity; the API validates at the boundary.
        sa.Column(
            "status",
            sa.String(16),
            nullable=False,
            server_default="new",
        ),
        sa.Column("admin_notes", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )
    op.create_index(
        "ix_general_feedback_status",
        "general_feedback",
        ["status"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_general_feedback_status",
        table_name="general_feedback",
    )
    op.drop_table("general_feedback")
