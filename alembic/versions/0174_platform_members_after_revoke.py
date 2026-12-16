"""Record as platform customers the people a revoked shop handed to the platform.

Revision ID: 0174_platform_members_after_revoke
Revises: 0173_purchase_contact_phone_index

Revoking a shop moves its orders and services to the platform, but its members and its former
owner were never recorded as platform customers. The platform could not find or open them, from
search or from the «👤 کاربر» button of its own notices, because only ``bot_users.reseller_id`` (the
shop that attributed a person first) was checked. This adds the missing ``bot_user_shops`` rows:

* every member of a shop that no longer exists, and that shop's former owner;
* every person with a platform order or an assigned platform service who is attributed to a shop
  and has no platform membership yet.

Set-based and idempotent (``ON CONFLICT DO NOTHING`` on the platform membership index). The
downgrade keeps the rows: they record real platform customers, and dropping them would hide those
people from the platform again.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0174_platform_members_after_revoke"
down_revision: Union[str, None] = "0173_purchase_contact_phone_index"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

REQUIRED_TABLES = frozenset({"bot_users", "bot_user_shops", "orders", "user_services", "reseller_profiles"})

# The shop_id IS NULL partial unique index is the platform membership: at most one row per person.
_INSERT_PLATFORM = """
INSERT INTO bot_user_shops (bot_user_id, shop_id)
SELECT DISTINCT person.id, NULL::integer FROM ({people}) AS person
WHERE EXISTS (SELECT 1 FROM bot_users u WHERE u.id = person.id)
ON CONFLICT (bot_user_id) WHERE shop_id IS NULL DO NOTHING
"""

_MEMBERS_OF_REMOVED_SHOPS = """
SELECT m.bot_user_id AS id FROM bot_user_shops m
WHERE m.shop_id IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM reseller_profiles p WHERE p.user_id = m.shop_id)
UNION
SELECT m.shop_id AS id FROM bot_user_shops m
WHERE m.shop_id IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM reseller_profiles p WHERE p.user_id = m.shop_id)
"""

_SHOP_ATTRIBUTED_PLATFORM_BUYERS = """
SELECT u.id AS id FROM bot_users u
WHERE u.reseller_id IS NOT NULL
  AND (
    EXISTS (SELECT 1 FROM orders o WHERE o.user_id = u.id AND o.reseller_id IS NULL)
    OR EXISTS (
      SELECT 1 FROM user_services s
      WHERE s.bot_user_id = u.id AND s.shop_id IS NULL AND NOT s.shop_needs_review
    )
  )
"""


def _ready() -> bool:
    return REQUIRED_TABLES <= set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if not _ready():
        return
    bind = op.get_bind()
    for people in (_MEMBERS_OF_REMOVED_SHOPS, _SHOP_ATTRIBUTED_PLATFORM_BUYERS):
        bind.execute(sa.text(_INSERT_PLATFORM.format(people=people)))


def downgrade() -> None:
    """Keep every membership row (see the module docstring)."""
