"""Remember when a customer was reminded of an unpaid order.

Revision ID: 0190_unpaid_order_reminder
Revises: 0189_referrer_plan_indexes

Adds the nullable ``orders.unpaid_reminded_at``; idempotent, and the downgrade drops only that column.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0190_unpaid_order_reminder"
down_revision: Union[str, None] = "0189_referrer_plan_indexes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE, COLUMN = "orders", "unpaid_reminded_at"


def _has_column() -> bool:
    return COLUMN in {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    if not _has_column():
        op.add_column(TABLE, sa.Column(COLUMN, sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    if _has_column():
        op.drop_column(TABLE, COLUMN)
