"""The ids moved services had in their old bot's own subscription links.

Revision ID: 0220_old_service_links
Revises: 0219_wheel_free_spins_granted

Starts empty and is filled only by an import from another bot. Idempotent; the downgrade drops the table, and the
services keep the link they have on the panel.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0220_old_service_links"
down_revision: Union[str, None] = "0219_wheel_free_spins_granted"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "old_service_links"


def _has_table() -> bool:
    return sa.inspect(op.get_bind()).has_table(TABLE)


def upgrade() -> None:
    if not _has_table():
        op.create_table(
            TABLE,
            sa.Column("token", sa.String(64), primary_key=True),
            sa.Column("service_id", sa.Integer(), sa.ForeignKey("user_services.id", ondelete="CASCADE"), nullable=False),
        )
    op.create_index(f"ix_{TABLE}_service_id", TABLE, ["service_id"], if_not_exists=True)


def downgrade() -> None:
    if _has_table():
        op.drop_table(TABLE)
