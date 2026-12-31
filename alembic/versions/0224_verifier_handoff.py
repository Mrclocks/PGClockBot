"""Record when a receipt delegated to the external verifier was handed to staff."""

from alembic import op
import sqlalchemy as sa

revision = "0224_verifier_handoff"
down_revision = "0223_receipt_verifier"
branch_labels = None
depends_on = None

TABLE = "payments"
COLUMN = "verifier_handoff_at"
INDEX = "ix_payments_verifier_waiting"


def _has_column() -> bool:
    return any(column["name"] == COLUMN for column in sa.inspect(op.get_bind()).get_columns(TABLE))


def _has_index() -> bool:
    return any(index["name"] == INDEX for index in sa.inspect(op.get_bind()).get_indexes(TABLE))


def upgrade() -> None:
    if not _has_column():
        op.add_column(TABLE, sa.Column(COLUMN, sa.DateTime(timezone=True), nullable=True))
    if not _has_index():
        op.create_index(
            INDEX, TABLE, ["receipt_at"],
            postgresql_where=sa.text("status = 'pending' AND verifier_destination IS NOT NULL"),
        )


def downgrade() -> None:
    if _has_index():
        op.drop_index(INDEX, table_name=TABLE)
    if _has_column():
        op.drop_column(TABLE, COLUMN)
