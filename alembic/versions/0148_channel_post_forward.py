"""Channel posts sent by forwarding the staff member's own message.

Revision ID: 0148_channel_post_forward
Revises: 0147_channel_post_modes

Adds ``channel_posts.source_chat_id`` and ``source_message_id`` (the message in the bot chat that is forwarded,
kept for a scheduled post) and ``buttons_message_id`` (the message under the post that carries its buttons when
Telegram does not let the bot add them to the forward itself). All nullable; existing rows stay as they are.
Idempotent; the downgrade drops only these columns.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0148_channel_post_forward"
down_revision: Union[str, None] = "0147_channel_post_modes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "channel_posts"
COLUMNS = ("source_chat_id", "source_message_id", "buttons_message_id")


def _columns(bind: sa.Connection) -> set[str]:
    return {column["name"] for column in sa.inspect(bind).get_columns(TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        return
    present = _columns(bind)
    for name in COLUMNS:
        if name not in present:
            op.add_column(TABLE, sa.Column(name, sa.BigInteger(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        return
    present = _columns(bind)
    for name in COLUMNS:
        if name in present:
            op.drop_column(TABLE, name)
