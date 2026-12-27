"""Warn a usage representative by the hours its balance lasts, and read its spending by time.

Revision ID: 0212_balance_runway
Revises: 0211_shop_rate_notices
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0212_balance_runway"
down_revision = "0211_shop_rate_notices"
branch_labels = None
depends_on = None

PROFILES, COLUMN = "reseller_profiles", "billing_warned_hours"
LEDGER, INDEX = "reseller_billing_transactions", "ix_reseller_billing_tx_shop_time"


def _has_column() -> bool:
    return COLUMN in {one["name"] for one in sa.inspect(op.get_bind()).get_columns(PROFILES)}


def _has_index() -> bool:
    return INDEX in {one["name"] for one in sa.inspect(op.get_bind()).get_indexes(LEDGER)}


def upgrade() -> None:
    if not _has_column():
        op.add_column(PROFILES, sa.Column(COLUMN, sa.Integer(), nullable=True))
    if not _has_index():
        op.create_index(INDEX, LEDGER, ["reseller_user_id", "created_at"])


def downgrade() -> None:
    if _has_index():
        op.drop_index(INDEX, table_name=LEDGER)
    if _has_column():
        op.drop_column(PROFILES, COLUMN)
