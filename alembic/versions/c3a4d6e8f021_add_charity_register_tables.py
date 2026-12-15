"""add charity register tables (CCEW into Postgres)

Revision ID: c3a4d6e8f021
Revises: b2f3c5d8e914
Create Date: 2026-05-20 09:30:00.000000

Task #96 — move the 1.1 GB CCEW JSON load out of the pandas-based
filter_charities.py hot path into Postgres-backed SQL queries.

See `app.db.models` (CharityRegister / CharityClassification /
CharityAreaOfOperation) for the full design rationale.
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c3a4d6e8f021'
down_revision: Union[str, Sequence[str], None] = 'b2f3c5d8e914'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ---------- charity_register ---------------------------------------
    op.create_table(
        "charity_register",
        sa.Column("organisation_number", sa.Integer(), primary_key=True),
        sa.Column(
            "registered_charity_number", sa.Integer(),
            nullable=False, index=True,
        ),
        sa.Column(
            "linked_charity_number", sa.Integer(),
            nullable=False, server_default="0",
        ),
        sa.Column("charity_name", sa.Text(), nullable=True),
        sa.Column(
            "charity_registration_status", sa.String(32), nullable=True,
        ),
        sa.Column("latest_income", sa.Float(), nullable=True),
        sa.Column("charity_contact_web", sa.Text(), nullable=True),
        sa.Column("charity_activities", sa.Text(), nullable=True),
        sa.Column(
            "register_source", sa.String(8),
            nullable=False, server_default="CCEW",
        ),
    )

    # Partial index for the "active + main + small" hot path. The
    # WHERE predicate matches the matcher's first-cut filter exactly,
    # so the index serves that query without scanning rows we'd
    # immediately discard.
    op.create_index(
        "ix_charity_register_active_main",
        "charity_register",
        ["linked_charity_number", "charity_registration_status", "latest_income"],
        postgresql_where=sa.text("linked_charity_number = 0"),
    )

    # GIN trigram indexes for the regex (~*) operator used by
    # filter_charities to match candidate name_keywords against
    # charity_name AND charity_activities. Postgres pg_trgm is
    # available by default on Fly Postgres.
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute(
        "CREATE INDEX ix_charity_register_name_trgm "
        "ON charity_register USING gin (charity_name gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX ix_charity_register_activities_trgm "
        "ON charity_register USING gin (charity_activities gin_trgm_ops)"
    )

    # ---------- charity_classification ---------------------------------
    op.create_table(
        "charity_classification",
        sa.Column("organisation_number", sa.Integer(), primary_key=True),
        sa.Column(
            "classification_type", sa.String(16), primary_key=True,
        ),
        sa.Column(
            "classification_code", sa.Integer(), primary_key=True,
        ),
        sa.Column(
            "registered_charity_number", sa.Integer(),
            nullable=False, index=True,
        ),
        sa.Column(
            "classification_description", sa.String(200), nullable=True,
        ),
    )

    # Lookup index for the matcher's classification-intersection query:
    # "give me all charities with What=109 AND Who=201".
    op.create_index(
        "ix_charity_classification_type_code",
        "charity_classification",
        ["classification_type", "classification_code", "registered_charity_number"],
    )

    # ---------- charity_area_of_operation ------------------------------
    op.create_table(
        "charity_area_of_operation",
        sa.Column("organisation_number", sa.Integer(), primary_key=True),
        sa.Column(
            "geographic_area_description", sa.String(500), primary_key=True,
        ),
        sa.Column(
            "registered_charity_number", sa.Integer(),
            nullable=False, index=True,
        ),
        sa.Column("geographic_area_type", sa.String(64), nullable=True),
        sa.Column("welsh_ind", sa.Boolean(), nullable=True),
    )

    # GIN trigram on the description column — same reasoning as the
    # charity_register name/activities indexes. Geography matches are
    # regex against this column.
    op.execute(
        "CREATE INDEX ix_charity_area_of_operation_desc_trgm "
        "ON charity_area_of_operation "
        "USING gin (geographic_area_description gin_trgm_ops)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_charity_area_of_operation_desc_trgm")
    op.drop_table("charity_area_of_operation")

    op.drop_index(
        "ix_charity_classification_type_code",
        table_name="charity_classification",
    )
    op.drop_table("charity_classification")

    op.execute("DROP INDEX IF EXISTS ix_charity_register_activities_trgm")
    op.execute("DROP INDEX IF EXISTS ix_charity_register_name_trgm")
    op.drop_index(
        "ix_charity_register_active_main",
        table_name="charity_register",
    )
    op.drop_table("charity_register")
