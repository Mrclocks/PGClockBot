"""Keep the packages shops already made for their sub-representatives out of their bots until they say so.

Revision ID: 0218_child_sales_default
Revises: 0217_child_applications

``child_sales_on`` now starts on. A shop that made packages while it was off and never chose may have priced
them only for itself, so its choice is written down as off. Idempotent; the downgrade changes nothing, because
off is what these shops had before.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0218_child_sales_default"
down_revision: Union[str, None] = "0217_child_applications"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text(
        "INSERT INTO reseller_settings (reseller_user_id, key, value) "
        "SELECT DISTINCT p.owner_shop_id, 'child_sales_on', '0' FROM child_packages p "
        "WHERE NOT EXISTS (SELECT 1 FROM reseller_settings s "
        "WHERE s.reseller_user_id = p.owner_shop_id AND s.key = 'child_sales_on')"
    ))


def downgrade() -> None:
    """Nothing to undo: the rows say what the shops had."""
