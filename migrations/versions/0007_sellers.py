"""Add sellers and seller_fees for seller (declutter) listings.

listings.seller_id (from 0001) points at sellers.id; the foreign key is not
added to the existing SQLite table, the code keeps them consistent.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-29 12:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'sellers',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('whatsapp', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('consent_share', sa.Boolean(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('purge_after', sa.DateTime(), nullable=True),
        sa.Column('purged_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'seller_fees',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('listing_code', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('seller_id', sa.Integer(), nullable=True),
        sa.Column('fee', sa.Integer(), nullable=False),
        sa.Column('mpesa_ref', sqlmodel.sql.sqltypes.AutoString(length=12), nullable=False),
        sa.Column('recorded_by', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('paid_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['listing_code'], ['listings.code']),
        sa.ForeignKeyConstraint(['seller_id'], ['sellers.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_seller_fees_listing_code', 'seller_fees', ['listing_code'])


def downgrade() -> None:
    op.drop_index('ix_seller_fees_listing_code', table_name='seller_fees')
    op.drop_table('seller_fees')
    op.drop_table('sellers')
