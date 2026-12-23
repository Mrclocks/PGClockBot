"""Someone who already has a representative account is not offered to apply for one."""

from __future__ import annotations

from app.db.models import BotUser, OrgPrincipal, Role
from app.services.reseller_access import is_representative
from tests.postgres_support import PostgresTestCase
from tests.representative_family import add_member


class ApplyHiddenTests(PostgresTestCase):
    async def test_a_linked_sub_representative_with_the_customer_role_is_recognised(self) -> None:
        async with self.Session() as session:
            parent = await add_member(session, "rep_one")
            child = await add_member(session, "sub_one", parent_id=parent.principal_id)
            person = BotUser(telegram_id=5001, role=Role.USER.value, referral_code="p1")
            stranger = BotUser(telegram_id=5002, role=Role.USER.value, referral_code="p2")
            session.add_all([person, stranger])
            await session.flush()
            (await session.get(OrgPrincipal, child.principal_id)).bot_user_id = person.id
            await session.commit()
            self.assertTrue(await is_representative(session, person))
            self.assertFalse(await is_representative(session, stranger))
            self.assertTrue(await is_representative(session, await session.get(BotUser, parent.shop_id)))
