"""Mark group messages and campaigns whose text is Telegram HTML; earlier rows are still sent as typed."""

from alembic import op
import sqlalchemy as sa

revision = "0226_group_message_html"
down_revision = "0225_receipt_verifier_settings"
branch_labels = None
depends_on = None

TABLES = ("broadcast_logs", "targeted_campaigns")
COLUMN = "is_html"


def _has_column(table: str) -> bool:
    return COLUMN in {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    for table in TABLES:
        if not _has_column(table):
            op.add_column(table, sa.Column(COLUMN, sa.Boolean(), nullable=False, server_default=sa.text("false")))


def downgrade() -> None:
    for table in TABLES:
        if _has_column(table):
            op.drop_column(table, COLUMN)
