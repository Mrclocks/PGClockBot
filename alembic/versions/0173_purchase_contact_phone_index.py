"""Find a shop's customer by the phone they verified, without storing the phone.

Revision ID: 0173_purchase_contact_phone_index
Revises: 0172_button_color_defaults

Staff search hashes a typed phone number the same way a verified contact is stored and looks the
hash up inside one shop. This adds the index for that lookup, ``(shop_key, phone_hash)`` on
``purchase_contacts``. Idempotent; the downgrade drops only the index, so every contact stays.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0173_purchase_contact_phone_index"
down_revision: Union[str, None] = "0172_button_color_defaults"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "purchase_contacts"
INDEX = "ix_purchase_contacts_shop_phone"


def _has_index() -> bool:
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return False
    return any(index["name"] == INDEX for index in inspector.get_indexes(TABLE))


def upgrade() -> None:
    if TABLE in sa.inspect(op.get_bind()).get_table_names() and not _has_index():
        op.create_index(INDEX, TABLE, ["shop_key", "phone_hash"])


def downgrade() -> None:
    if _has_index():
        op.drop_index(INDEX, table_name=TABLE)
