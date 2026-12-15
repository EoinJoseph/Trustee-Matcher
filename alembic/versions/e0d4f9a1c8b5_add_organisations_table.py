"""add organisations table

Revision ID: e0d4f9a1c8b5
Revises: d8e9f4a2b6c1
Create Date: 2026-05-21 22:00:00.000000

Task #138 — Jane Doe wants cohort-based browsing. Researchers work with
groups (e.g. "Google cohort", "Barclays cohort") containing N
candidates each. New journey: login -> org list -> click org -> see
its candidates -> click candidate -> existing per-candidate page.

DECISIONS (locked with Eoin):
- One org per candidate (not many-to-many).
- Org schema v1: name + logo_color hex (skip description + contact
  for v1; can add later without migration if cheap).
- Migration creates an "unassigned" org, backfills all existing
  candidates into it. candidates.organisation_id becomes NOT NULL.
- ON DELETE SET NULL semantics chosen because we'd rather a
  candidate end up unassigned than ghost-disappear if their org
  is deleted (researcher cleanup flow: move candidates first,
  then delete org).
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = 'e0d4f9a1c8b5'
down_revision: Union[str, Sequence[str], None] = 'd8e9f4a2b6c1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "organisations",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        # Optional hex colour for the banner (e.g. "#4F46E5"). Logo
        # upload is a future iteration — colour-only keeps the v1
        # surface tiny.
        sa.Column("logo_color", sa.String(7), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    # Seed the "Unassigned" placeholder org BEFORE we add the FK
    # column, so the backfill UPDATE below can reference it.
    op.execute(
        "INSERT INTO organisations (id, name, logo_color) "
        "VALUES ('unassigned', 'Unassigned', '#9CA3AF')"
    )

    # Add the FK column (nullable initially so we can backfill).
    op.add_column(
        "candidates",
        sa.Column("organisation_id", sa.String(64), nullable=True),
    )

    # Backfill existing candidates to the Unassigned org. Done with
    # a single UPDATE statement; trivial at TU's current scale
    # (~5-10 candidates).
    op.execute(
        "UPDATE candidates SET organisation_id = 'unassigned' "
        "WHERE organisation_id IS NULL"
    )

    # Now make the column NOT NULL and wire up the FK constraint.
    op.alter_column("candidates", "organisation_id", nullable=False)
    op.create_foreign_key(
        "fk_candidates_organisation",
        "candidates",
        "organisations",
        ["organisation_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # Index for the "list candidates by org" query pattern.
    op.create_index(
        "ix_candidates_organisation_id",
        "candidates",
        ["organisation_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_candidates_organisation_id", table_name="candidates")
    op.drop_constraint(
        "fk_candidates_organisation",
        "candidates",
        type_="foreignkey",
    )
    op.drop_column("candidates", "organisation_id")
    op.drop_table("organisations")
