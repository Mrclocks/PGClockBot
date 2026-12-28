"""How many sub-representatives a representative package allows.

Revision ID: 0215_plan_max_children
Revises: 0214_family_periods

``reseller_plans.max_children`` starts at 0, any number, so packages that exist now work as before.
Idempotent; the downgrade drops only this column.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0215_plan_max_children"
down_revision: Union[str, None] = "0214_family_periods"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PLANS, LIMIT = "reseller_plans", "max_children"


def _has_column() -> bool:
    return LIMIT in {column["name"] for column in sa.inspect(op.get_bind()).get_columns(PLANS)}


def upgrade() -> None:
    if not _has_column():
        op.add_column(PLANS, sa.Column(LIMIT, sa.Integer(), nullable=False, server_default=sa.text("0")))


def downgrade() -> None:
    if _has_column():
        op.drop_column(PLANS, LIMIT)
