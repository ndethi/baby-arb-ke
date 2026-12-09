"""Inbox replies (Phase 5b): the buyer's id, the tier and the suggested reply per thread.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-07 18:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('conversations') as batch:
        batch.add_column(sa.Column('buyer_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
        batch.add_column(sa.Column('tier', sqlmodel.sql.sqltypes.AutoString(length=4),
                                   nullable=True))
        batch.add_column(sa.Column('suggestion', sqlmodel.sql.sqltypes.AutoString(),
                                   nullable=True))
        batch.add_column(sa.Column('suggestion_seq', sa.Integer(), nullable=False,
                                   server_default='0'))


def downgrade() -> None:
    with op.batch_alter_table('conversations') as batch:
        batch.drop_column('suggestion_seq')
        batch.drop_column('suggestion')
        batch.drop_column('tier')
        batch.drop_column('buyer_id')
