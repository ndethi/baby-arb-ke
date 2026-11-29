"""Add sales: one row per sale (price, channel, collected); no buyer details.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-29 11:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'sales',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('listing_code', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('price', sa.Integer(), nullable=False),
        sa.Column('price_source', sqlmodel.sql.sqltypes.AutoString(length=8), nullable=False),
        sa.Column('channel', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('status', sqlmodel.sql.sqltypes.AutoString(length=10), nullable=False),
        sa.Column('sold_by', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('fb_marked', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('sold_at', sa.DateTime(), nullable=False),
        sa.Column('collected_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['listing_code'], ['listings.code']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_sales_listing_code', 'sales', ['listing_code'])


def downgrade() -> None:
    op.drop_index('ix_sales_listing_code', table_name='sales')
    op.drop_table('sales')
