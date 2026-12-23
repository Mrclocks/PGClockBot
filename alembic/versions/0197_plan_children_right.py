"""Representative packages whose new representatives may create sub-representatives.

Revision ID: 0197_plan_children_right
Revises: 0196_receipt_texts

``reseller_plans.can_create_children`` starts off, so packages that exist now make the same
representatives as before. Idempotent; the downgrade drops only this column.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0197_plan_children_right"
down_revision: Union[str, None] = "0196_receipt_texts"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PLANS, RIGHT = "reseller_plans", "can_create_children"


def _has_column() -> bool:
    return RIGHT in {column["name"] for column in sa.inspect(op.get_bind()).get_columns(PLANS)}


def upgrade() -> None:
    if not _has_column():
        op.add_column(PLANS, sa.Column(RIGHT, sa.Boolean(), nullable=False, server_default=sa.text("false")))


def downgrade() -> None:
    if _has_column():
        op.drop_column(PLANS, RIGHT)
