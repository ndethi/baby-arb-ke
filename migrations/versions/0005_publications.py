"""Add publications: one row per post on Instagram or the Facebook Page.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-29 09:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'publications',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('listing_code', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('schedule_id', sa.Integer(), nullable=True),
        sa.Column('platform', sqlmodel.sql.sqltypes.AutoString(length=16), nullable=False),
        sa.Column('kind', sqlmodel.sql.sqltypes.AutoString(length=16), nullable=False),
        sa.Column('post_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('url', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('status', sqlmodel.sql.sqltypes.AutoString(length=10), nullable=False),
        sa.Column('error', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('published_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['listing_code'], ['listings.code']),
        sa.ForeignKeyConstraint(['schedule_id'], ['schedule.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_publications_listing_code', 'publications', ['listing_code'])


def downgrade() -> None:
    op.drop_index('ix_publications_listing_code', table_name='publications')
    op.drop_table('publications')
