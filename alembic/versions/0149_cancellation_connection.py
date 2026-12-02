"""How a service was used when its cancellation was requested.

Revision ID: 0149_cancellation_connection
Revises: 0148_channel_post_forward

Adds to ``service_cancellations`` the panel facts read when the request is made (last connection, last
subscription update, subscription client, used and total traffic, and when they were read) and the
number of refunds the customer already had in the same shop. All nullable; existing requests keep NULL
and their staff message stays as before. Idempotent; the downgrade drops only these columns.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0149_cancellation_connection"
down_revision: Union[str, None] = "0148_channel_post_forward"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "service_cancellations"


def _columns() -> tuple[sa.Column, ...]:
    return (
        sa.Column("connection_read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_online_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sub_updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sub_client", sa.String(255), nullable=True),
        sa.Column("used_bytes", sa.BigInteger(), nullable=True),
        sa.Column("data_limit_bytes", sa.BigInteger(), nullable=True),
        sa.Column("prior_refunds", sa.Integer(), nullable=True),
    )


def _present(bind: sa.Connection) -> set[str]:
    return {column["name"] for column in sa.inspect(bind).get_columns(TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        return
    present = _present(bind)
    for column in _columns():
        if column.name not in present:
            op.add_column(TABLE, column)


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        return
    present = _present(bind)
    for column in reversed(_columns()):
        if column.name in present:
            op.drop_column(TABLE, column.name)
