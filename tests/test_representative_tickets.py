"""Support tickets of a sub-representative: opened, answered and kept inside its own shop."""

from __future__ import annotations

from app.api.ticket_canned_pages import canned_desk
from app.services.panel_tickets import (
    can_access_panel_tickets,
    count_answered_unread,
    create_ticket,
    get_ticket,
    list_tickets,
    reply_ticket,
)
from app.services.support_nav import support_tabs
from tests.postgres_support import PostgresTestCase
from tests.representative_family import Member, add_member

OWNER = {"role": "admin", "username": "root"}


def _staff(member: Member, *, linked: bool = True) -> dict:
    staff = {
        "role": "principal", "username": member.pg_username, "org_principal_id": member.principal_id,
        "org_depth": 2, "org_status": "active", "permissions": ["tickets", "shop_settings"],
    }
    if linked:
        staff |= {"reseller_profile_id": member.profile_id, "bot_user_id": member.shop_id}
    return staff


class SubRepresentativeTicketTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            self.parent = await add_member(session, "rep_one")
            self.child = await add_member(session, "sub_one", parent_id=self.parent.principal_id)
            self.sibling = await add_member(session, "sub_two", parent_id=self.parent.principal_id)
            await session.commit()

    async def test_ticket_round_trip_with_the_platform(self) -> None:
        staff = _staff(self.child)
        async with self.Session() as session:
            ticket = await create_ticket(session, staff, subject="مشکل اتصال", body="<b>سلام</b>")
            await reply_ticket(session, OWNER, ticket.id, body="بررسی شد")
            self.assertEqual(await count_answered_unread(session, staff), 1)
            self.assertEqual([row.id for row in await list_tickets(session, staff)], [ticket.id])

    async def test_other_representatives_cannot_read_it(self) -> None:
        async with self.Session() as session:
            ticket = await create_ticket(session, _staff(self.child), subject="مشکل اتصال", body="سلام")
            for other in (self.sibling, self.parent):
                self.assertIsNone(await get_ticket(session, _staff(other), ticket.id))
                self.assertEqual(await list_tickets(session, _staff(other)), [])
                with self.assertRaises(PermissionError):
                    await reply_ticket(session, _staff(other), ticket.id, body="x")

    async def test_a_login_without_an_active_shop_has_no_tickets(self) -> None:
        staff = _staff(self.child, linked=False)
        self.assertFalse(can_access_panel_tickets(staff))
        async with self.Session() as session:
            with self.assertRaises(PermissionError):
                await create_ticket(session, staff, subject="مشکل اتصال", body="سلام")

    def test_the_support_page_and_its_replies_open_for_its_own_desk(self) -> None:
        staff = _staff(self.child)
        self.assertTrue(support_tabs(staff).tickets)
        self.assertEqual(canned_desk(staff), self.child.shop_id)
