"""add logo_image to organisations

Revision ID: f1a5c8d3b297
Revises: e0d4f9a1c8b5
Create Date: 2026-05-27 22:00:00.000000

Task #166 — researchers want to upload an actual logo (Google,
Barclays, etc.) for each organisation, not just pick a colour. The
image is stored as a base64 data URL directly in the column — no
S3 or external storage. Image is capped at ~280KB (200KB binary +
~40% base64 overhead) at the API layer; TEXT in Postgres handles
this with no size penalty for the NULL-default majority of rows.

Falls back to the existing coloured chip when NULL, so this is a
fully backwards-compatible change.
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'f1a5c8d3b297'
down_revision: Union[str, Sequence[str], None] = 'e0d4f9a1c8b5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "organisations",
        sa.Column("logo_image", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("organisations", "logo_image")
