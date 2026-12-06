"""The shop username an applicant asked for in a reseller application.

Revision ID: 0160_reseller_app_username
Revises: 0159_payment_review_rich

Adds nullable ``reseller_applications.requested_username``: the final name (with the main admin's prefix
and suffix) the applicant chose in the bot. Approval creates the shop under it while it is still free.
Existing rows stay empty and keep a generated name. Idempotent; the downgrade drops only this column.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0160_reseller_app_username"
down_revision: Union[str, None] = "0159_payment_review_rich"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "reseller_applications"
COLUMN = "requested_username"


def _has_column(bind: sa.Connection) -> bool:
    return COLUMN in {column["name"] for column in sa.inspect(bind).get_columns(TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE) or _has_column(bind):
        return
    op.add_column(TABLE, sa.Column(COLUMN, sa.String(length=128), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table(TABLE) and _has_column(bind):
        op.drop_column(TABLE, COLUMN)
