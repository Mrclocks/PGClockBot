"""Keep the encrypted destination shown for orders delegated to an external verifier."""

from alembic import op
import sqlalchemy as sa

revision = "0223_receipt_verifier"
down_revision = "0222_trial_quota"
branch_labels = None
depends_on = None
COLUMN = "verifier_destination"


def _exists() -> bool:
    return any(c["name"] == COLUMN for c in sa.inspect(op.get_bind()).get_columns("payments"))


def upgrade() -> None:
    if not _exists():
        op.add_column("payments", sa.Column(COLUMN, sa.Text(), nullable=True))


def downgrade() -> None:
    if _exists():
        op.drop_column("payments", COLUMN)
