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

A revoked reseller's own account also stayed attributed to the shop that saw them first, so that
shop, not the platform, held their account-wide actions (block, delete, role). Revoking now hands
the account to the platform; this repairs past revokes the same way. A former reseller is a plain
user with no reseller profile and at least one sign of having run a shop: an approved reseller
application (revoking never closes it), shop settings of their own, or customers recorded in their
shop. For each, the attributing shop (when it still exists) keeps them as a member dated from the
person's arrival, then ``reseller_id`` and the ``owner_principal_id`` that mirrored it are cleared.
The ids and former shops are written to the migration log.

Set-based and idempotent (``ON CONFLICT DO NOTHING``; a second run finds nobody left to hand over).
The downgrade keeps every row and attribution: the membership rows record real customers, and an
attribution moved back would return a former reseller's account to a shop that no longer sold it.
"""

from __future__ import annotations

import logging
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0174_platform_members_after_revoke"
down_revision: Union[str, None] = "0173_purchase_contact_phone_index"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.runtime.migration")

REQUIRED_TABLES = frozenset({
    "bot_users", "bot_user_shops", "orders", "user_services", "reseller_profiles",
    "reseller_applications", "reseller_settings",
})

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

_FORMER_RESELLERS = """
SELECT u.id, u.reseller_id FROM bot_users u
WHERE u.role = 'user'
  AND u.reseller_id IS NOT NULL
  AND u.reseller_id <> u.id
  AND NOT EXISTS (SELECT 1 FROM reseller_profiles p WHERE p.user_id = u.id)
  AND (
    EXISTS (SELECT 1 FROM reseller_applications a WHERE a.user_id = u.id AND a.status = 'approved')
    OR EXISTS (SELECT 1 FROM reseller_settings s WHERE s.reseller_user_id = u.id)
    OR EXISTS (SELECT 1 FROM bot_user_shops m WHERE m.shop_id = u.id)
  )
ORDER BY u.id
"""

_KEEP_IN_FIRST_SHOP = """
INSERT INTO bot_user_shops (bot_user_id, shop_id, created_at)
SELECT u.id, u.reseller_id, COALESCE(u.created_at, now()) FROM bot_users u
WHERE u.id IN :ids
  AND EXISTS (SELECT 1 FROM reseller_profiles p WHERE p.user_id = u.reseller_id)
ON CONFLICT (bot_user_id, shop_id) WHERE shop_id IS NOT NULL DO NOTHING
"""

_PLATFORM_MEMBERS = """
INSERT INTO bot_user_shops (bot_user_id, shop_id)
SELECT u.id, NULL::integer FROM bot_users u WHERE u.id IN :ids
ON CONFLICT (bot_user_id) WHERE shop_id IS NULL DO NOTHING
"""

_HAND_TO_PLATFORM = """
UPDATE bot_users SET reseller_id = NULL, owner_principal_id = NULL
WHERE id IN :ids AND role = 'user' AND reseller_id IS NOT NULL
"""


def _expanding(sql: str) -> sa.TextClause:
    return sa.text(sql).bindparams(sa.bindparam("ids", expanding=True))


def _hand_former_resellers_to_platform(bind: sa.Connection) -> None:
    former = bind.execute(sa.text(_FORMER_RESELLERS)).all()
    if not former:
        return
    ids = [int(row.id) for row in former]
    for sql in (_KEEP_IN_FIRST_SHOP, _PLATFORM_MEMBERS, _HAND_TO_PLATFORM):
        bind.execute(_expanding(sql), {"ids": ids})
    logger.info(
        "0174: %s former resellers handed to the platform (user -> former shop): %s",
        len(former), ", ".join(f"{int(row.id)}->{int(row.reseller_id)}" for row in former),
    )


def _ready() -> bool:
    return REQUIRED_TABLES <= set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if not _ready():
        return
    bind = op.get_bind()
    _hand_former_resellers_to_platform(bind)
    for people in (_MEMBERS_OF_REMOVED_SHOPS, _SHOP_ATTRIBUTED_PLATFORM_BUYERS):
        bind.execute(sa.text(_INSERT_PLATFORM.format(people=people)))


def downgrade() -> None:
    """Keep every membership row and attribution (see the module docstring)."""
