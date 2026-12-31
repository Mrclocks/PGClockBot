"""Keep each shop's external receipt verifier in the database, so it is set without touching the server."""

from alembic import op
import sqlalchemy as sa

revision = "0225_receipt_verifier_settings"
down_revision = "0224_verifier_handoff"
branch_labels = None
depends_on = None

TABLE = "receipt_verifiers"
INDEX = "uq_receipt_verifiers_shop"


def _has_table() -> bool:
    return TABLE in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if not _has_table():
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("shop_id", sa.Integer(), sa.ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True),
            sa.Column("url", sa.String(500), nullable=False),
            sa.Column("token_encrypted", sa.Text(), nullable=False),
            sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("last_outcome", sa.String(16), nullable=True),
            sa.Column("last_outcome_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    op.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {INDEX} ON {TABLE} (coalesce(shop_id, 0))")


def downgrade() -> None:
    if _has_table():
        op.drop_table(TABLE)
