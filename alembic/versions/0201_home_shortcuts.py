"""The home page's shortcuts, chosen by each staff member.

Revision ID: 0201_home_shortcuts
Revises: 0200_code_categories
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0201_home_shortcuts"
down_revision = "0200_code_categories"
branch_labels = None
depends_on = None

TABLE = "panel_home_shortcuts"


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("staff_key", sa.String(128), primary_key=True),
            sa.Column("keys", sa.String(255), server_default="", nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
