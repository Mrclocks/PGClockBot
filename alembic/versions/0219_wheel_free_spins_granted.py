"""How many daily free spins of the lucky wheel a customer was already given today.

Revision ID: 0219_wheel_free_spins_granted
Revises: 0218_child_sales_default

Without it a customer whose counters were made today, or whose shop raised the allowance today, was taken for one who had
already had their free spins. Today's rows start with what they had and used, so an upgrade gives nobody a second
allowance and everybody the one they missed. Idempotent.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0219_wheel_free_spins_granted"
down_revision: Union[str, None] = "0218_child_sales_default"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "lucky_wheel_user_state"
COLUMN = "free_spins_granted"
# A spin won on the wheel is free too, but it is not part of the daily allowance.
GIVEN_TODAY = """
UPDATE lucky_wheel_user_state AS state
SET free_spins_granted = COALESCE(state.free_spins_balance, 0) + (
    SELECT count(*) FROM lucky_wheel_spins AS spin
    WHERE spin.user_id = state.user_id
      AND spin.reseller_id IS NOT DISTINCT FROM state.reseller_id
      AND spin.used_free_spin
      AND to_char(spin.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD') = state.spins_day
      AND COALESCE(spin.meta_json, '') NOT LIKE '%"bonus_spin": true%'
)
WHERE state.spins_day = to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD')
"""


def _has_column() -> bool:
    return COLUMN in {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    if _has_column():
        return
    op.add_column(TABLE, sa.Column(COLUMN, sa.Integer(), nullable=False, server_default=sa.text("0")))
    op.execute(sa.text(GIVEN_TODAY))


def downgrade() -> None:
    if _has_column():
        op.drop_column(TABLE, COLUMN)
