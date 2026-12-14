"""The wallet a crypto payment was sent to.

Revision ID: 0158_payment_crypto_wallet
Revises: 0157_plan_category_sales

``payments`` gains the network and the address of the wallet the customer was shown, so staff know
which wallet to check a receipt against when a shop has several. Both are nullable: payments by
other methods, and older rows, keep NULL. Idempotent; the downgrade drops the columns and keeps
every row.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0158_payment_crypto_wallet"
down_revision: Union[str, None] = "0157_plan_category_sales"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "payments"
COLUMNS: tuple[tuple[str, sa.types.TypeEngine], ...] = (
    ("crypto_network", sa.String(32)),
    ("crypto_address", sa.String(256)),
)


def _columns(bind: sa.Connection) -> set[str]:
    return {column["name"] for column in sa.inspect(bind).get_columns(TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        return
    present = _columns(bind)
    for name, kind in COLUMNS:
        if name not in present:
            op.add_column(TABLE, sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        return
    present = _columns(bind)
    for name, _kind in COLUMNS:
        if name in present:
            op.drop_column(TABLE, name)
