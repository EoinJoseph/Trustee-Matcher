"""add match_feedback table

Revision ID: 53e9d6a94f54
Revises: d63065527690
Create Date: 2026-05-03 22:30:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '53e9d6a94f54'
down_revision: Union[str, Sequence[str], None] = 'd63065527690'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create the match_feedback table.

    Captures researcher thumbs-up / thumbs-down feedback on individual
    matches plus an optional comment. Unique on
    (user_email, candidate_id, charity_number, match_type) so each
    researcher has exactly one rating per match — re-rating updates
    the existing row rather than appending a new one.
    """
    op.create_table(
        'match_feedback',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('user_email', sa.String(length=320), nullable=False),
        sa.Column('candidate_id', sa.String(length=64), nullable=False),
        sa.Column('charity_number', sa.String(length=32), nullable=False),
        sa.Column('match_type', sa.String(length=32), nullable=False),
        sa.Column('rating', sa.String(length=16), nullable=False),
        sa.Column('comment', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['candidate_id'], ['candidates.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'user_email',
            'candidate_id',
            'charity_number',
            'match_type',
            name='uq_match_feedback_user_candidate_charity_type',
        ),
    )
    op.create_index(
        op.f('ix_match_feedback_user_email'),
        'match_feedback',
        ['user_email'],
        unique=False,
    )
    op.create_index(
        op.f('ix_match_feedback_candidate_id'),
        'match_feedback',
        ['candidate_id'],
        unique=False,
    )


def downgrade() -> None:
    """Drop the match_feedback table."""
    op.drop_index(
        op.f('ix_match_feedback_candidate_id'),
        table_name='match_feedback',
    )
    op.drop_index(
        op.f('ix_match_feedback_user_email'),
        table_name='match_feedback',
    )
    op.drop_table('match_feedback')
