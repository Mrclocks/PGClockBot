"""Cached connection and current-period usage of each service.

Revision ID: 0155_service_activity
Revises: 0154_cancellation_connection

Adds to ``user_services`` the last connection, used and total volume of the current period, and when
the activity sweep read them. Audiences such as «not connected lately» and «volume running out» read
these instead of calling the panel per customer. All nullable; a service stays out of those audiences
until the sweep has read it. Idempotent; the downgrade drops only these columns.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0155_service_activity"
down_revision: Union[str, None] = "0154_cancellation_connection"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "user_services"


def _columns() -> tuple[sa.Column, ...]:
    return (
        sa.Column("activity_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("activity_online_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("activity_used_bytes", sa.BigInteger(), nullable=True),
        sa.Column("activity_limit_bytes", sa.BigInteger(), nullable=True),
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
