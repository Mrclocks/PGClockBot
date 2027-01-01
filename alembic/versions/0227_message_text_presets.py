"""Ready texts staff put into their messages to customers.

Revision ID: 0227_message_text_presets
Revises: 0226_group_message_html

``shop_key`` is the shop (0 = platform); a name is used once per shop. Idempotent: the table is only made when
missing. The downgrade drops it; messages already sent keep their own text.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0227_message_text_presets"
down_revision: Union[str, None] = "0226_group_message_html"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "message_text_presets"


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("shop_key", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("name", sa.String(40), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("shop_key", "name", name="uq_message_text_presets_shop_name"),
    )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
