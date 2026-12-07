"""Let a customer name a service and silence its low-volume and low-time alerts.

Revision ID: 0161_service_nickname_alert_mute
Revises: 0160_reseller_app_username

``user_services.display_name`` is the customer's own label for a service (the panel username does not
change). ``user_services.alerts_muted`` keeps the usage-alert job from messaging about that service.
Both are cleared when a service changes owner. Idempotent; the downgrade drops both columns and keeps
every row.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0161_service_nickname_alert_mute"
down_revision: Union[str, None] = "0160_reseller_app_username"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "user_services"


def _columns() -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(TABLE):
        return set()
    return {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table(TABLE):
        return
    existing = _columns()
    if "display_name" not in existing:
        op.add_column(TABLE, sa.Column("display_name", sa.String(length=32), nullable=True))
    if "alerts_muted" not in existing:
        op.add_column(
            TABLE, sa.Column("alerts_muted", sa.Boolean(), nullable=False, server_default=sa.text("false"))
        )


def downgrade() -> None:
    existing = _columns()
    if "alerts_muted" in existing:
        op.drop_column(TABLE, "alerts_muted")
    if "display_name" in existing:
        op.drop_column(TABLE, "display_name")
