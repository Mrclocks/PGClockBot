"""Channel post tools: publishing options, removal and pinning, the forwarded post's buttons text, drafts.

Revision ID: 0179_channel_post_tools
Revises: 0178_owner_telegram_links

Adds to ``channel_posts``: ``silent``, ``protect_content`` and ``link_preview`` (the publishing options a
scheduled post keeps), ``delete_after`` (when the bot removes its own post, with a partial index for the due
scan) and ``pinned``. Adds ``shop_channels.buttons_caption`` (the text of the message that carries a forwarded
post's buttons) and the ``channel_post_drafts`` table. New columns are nullable or have a server default, so
existing rows stay as they are. Idempotent; the downgrade drops only what this revision added.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0179_channel_post_tools"
down_revision: Union[str, None] = "0178_owner_telegram_links"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

POSTS = "channel_posts"
CHANNELS = "shop_channels"
DRAFTS = "channel_post_drafts"
DELETE_INDEX = "ix_channel_posts_delete_due"
DRAFT_INDEX = "ix_channel_post_drafts_shop_key_id"


def _post_columns() -> list[sa.Column]:
    return [
        sa.Column("silent", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("protect_content", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("link_preview", sa.String(8), nullable=False, server_default="show"),
        sa.Column("delete_after", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pinned", sa.Boolean(), nullable=False, server_default=sa.false()),
    ]


def _columns(bind: sa.Connection, table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(bind).get_columns(table)}


def _indexes(bind: sa.Connection, table: str) -> set[str]:
    return {index["name"] for index in sa.inspect(bind).get_indexes(table)}


def _upgrade_posts(bind: sa.Connection) -> None:
    present = _columns(bind, POSTS)
    for column in _post_columns():
        if column.name not in present:
            op.add_column(POSTS, column)
    if DELETE_INDEX not in _indexes(bind, POSTS):
        op.create_index(DELETE_INDEX, POSTS, ["delete_after"], postgresql_where=sa.text("delete_after IS NOT NULL"))


def _create_drafts() -> None:
    op.create_table(
        DRAFTS,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("shop_key", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("title", sa.String(64), nullable=False, server_default=""),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("media_kind", sa.String(8), nullable=True),
        sa.Column("media_file_id", sa.String(256), nullable=True),
        sa.Column("buttons", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(DRAFT_INDEX, DRAFTS, ["shop_key", "id"])


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table(POSTS):
        _upgrade_posts(bind)
    if inspector.has_table(CHANNELS) and "buttons_caption" not in _columns(bind, CHANNELS):
        op.add_column(CHANNELS, sa.Column("buttons_caption", sa.String(64), nullable=True))
    if not inspector.has_table(DRAFTS):
        _create_drafts()


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table(DRAFTS):
        op.drop_table(DRAFTS)
    if inspector.has_table(CHANNELS) and "buttons_caption" in _columns(bind, CHANNELS):
        op.drop_column(CHANNELS, "buttons_caption")
    if not inspector.has_table(POSTS):
        return
    if DELETE_INDEX in _indexes(bind, POSTS):
        op.drop_index(DELETE_INDEX, table_name=POSTS)
    present = _columns(bind, POSTS)
    for column in _post_columns():
        if column.name in present:
            op.drop_column(POSTS, column.name)
