"""add source_recommendations table

Revision ID: a4c7d92b8e15
Revises: 8d2c1f5e7a13
Create Date: 2026-05-14 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a4c7d92b8e15'
down_revision: Union[str, Sequence[str], None] = '8d2c1f5e7a13'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Researcher feedback channel — see
    `app.db.models.SourceRecommendation` for the docstring.

    Powers the 4-weeks-after-deploy iteration loop where researchers
    suggest new sources or report gaps in pipeline quality.
    """
    op.create_table(
        "source_recommendations",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_email", sa.String(254), nullable=False),
        sa.Column("pipeline_type", sa.String(32), nullable=False),
        sa.Column("source_name", sa.String(200), nullable=True),
        sa.Column("source_url", sa.String(500), nullable=True),
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_source_recommendations_user_email",
        "source_recommendations",
        ["user_email"],
    )
    op.create_index(
        "ix_source_recommendations_pipeline_type",
        "source_recommendations",
        ["pipeline_type"],
    )
    op.create_index(
        "ix_source_recommendations_created_at",
        "source_recommendations",
        ["created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_source_recommendations_created_at",
        table_name="source_recommendations",
    )
    op.drop_index(
        "ix_source_recommendations_pipeline_type",
        table_name="source_recommendations",
    )
    op.drop_index(
        "ix_source_recommendations_user_email",
        table_name="source_recommendations",
    )
    op.drop_table("source_recommendations")
