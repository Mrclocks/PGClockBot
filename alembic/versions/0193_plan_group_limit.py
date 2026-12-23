"""Representative packages that limit their representatives to the package's PasarGuard groups.

Revision ID: 0193_plan_group_limit
Revises: 0192_shop_access_pending

``reseller_plans.limit_to_groups`` starts off, so packages that exist now keep giving the role they
gave before. Idempotent; the downgrade drops only this column.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0193_plan_group_limit"
down_revision: Union[str, None] = "0192_shop_access_pending"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PLANS, LIMIT = "reseller_plans", "limit_to_groups"


def _has_column() -> bool:
    return LIMIT in {column["name"] for column in sa.inspect(op.get_bind()).get_columns(PLANS)}


def upgrade() -> None:
    if not _has_column():
        op.add_column(PLANS, sa.Column(LIMIT, sa.Boolean(), nullable=False, server_default=sa.text("false")))


def downgrade() -> None:
    if _has_column():
        op.drop_column(PLANS, LIMIT)
