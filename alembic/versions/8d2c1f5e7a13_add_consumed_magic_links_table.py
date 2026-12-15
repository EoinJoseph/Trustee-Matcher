"""add consumed_magic_links table

Revision ID: 8d2c1f5e7a13
Revises: 4f8e2b1a93c6
Create Date: 2026-05-11 14:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '8d2c1f5e7a13'
down_revision: Union[str, Sequence[str], None] = '4f8e2b1a93c6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Pre-deploy security — record consumed magic-link tokens so
    they can't be replayed within their 15-min TTL.

    See `app.db.models.ConsumedMagicLink` for the threat model.
    Single index on consumed_at supports the cleanup-old-rows sweep.
    """
    op.create_table(
        "consumed_magic_links",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column(
            "consumed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "expires_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_consumed_magic_links_consumed_at",
        "consumed_magic_links",
        ["consumed_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_consumed_magic_links_consumed_at",
        table_name="consumed_magic_links",
    )
    op.drop_table("consumed_magic_links")
