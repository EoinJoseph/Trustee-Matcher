"""add postcode to charity_register

Revision ID: d8e9f4a2b6c1
Revises: c3a4d6e8f021
Create Date: 2026-05-21 18:00:00.000000

Task #142 — for tight-geo candidates (e.g. London or Essex only),
the existing area_of_operation filter is too permissive: any charity
whose declared operating areas include London passes, even if they're
physically based in Tunbridge Wells. Adding charity_contact_postcode
lets us filter on WHERE THEY ARE BASED, not just where they declare
they operate.

The postcode column starts NULL on existing rows. A backfill script
streams CCEW publicextract.charity.json and UPDATEs each row's
postcode from the JSON's `charity_contact_postcode` field.

We also add a btree index on the first 4 chars of the postcode (the
outward code is at most 4 chars) so the prefix LIKE queries this
enables stay fast on a 397K-row table.
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd8e9f4a2b6c1'
down_revision: Union[str, Sequence[str], None] = 'c3a4d6e8f021'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "charity_register",
        sa.Column("charity_contact_postcode", sa.String(16), nullable=True),
    )
    # Index the leading 4 chars of postcode for fast prefix scans —
    # the outward (first half) of a UK postcode is at most 4 chars.
    # Example queries:
    #   WHERE charity_contact_postcode LIKE 'E%'
    #   WHERE charity_contact_postcode LIKE 'CM%'
    # btree on substring(...) is the right shape for these.
    op.execute(
        "CREATE INDEX ix_charity_register_postcode_prefix "
        "ON charity_register (UPPER(SUBSTRING(charity_contact_postcode, 1, 4)))"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_charity_register_postcode_prefix")
    op.drop_column("charity_register", "charity_contact_postcode")
