"""The tag behind a customer's name in every list: who gets one, how it is written, and whose marks it may show."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from app.api.app import templates
from app.db.models import BotUser, BotUserShop, Plan, ResellerProfile, UserService
from app.services.customer_row import Mark
from app.services.person_tags import representative_tags, tags_by_panel_username, tags_for_ids, tags_of
from app.services.user_card import USER_CARD_PERMISSION
from tests.postgres_support import PostgresTestCase, add_shop_users

PLATFORM = {"role": "admin", "org_principal_id": 1, "org_depth": 0, "org_status": "active"}
SHOP, OTHER_SHOP = 41, 42


def shop_staff(shop_id: int) -> dict:
    return {"role": "reseller", "bot_user_id": shop_id, "id": shop_id, "username": f"shop{shop_id}",
            "permissions": [USER_CARD_PERMISSION]}


def person(user_id: int, **fields: object) -> BotUser:
    return BotUser(id=user_id, telegram_id=9000 + user_id, referral_code=f"c{user_id}", full_name=f"مشتری {user_id}", **fields)


def texts(tags: dict, key: object) -> list[str]:
    return [word.text for word in tags.get(key, [])]


class PersonTagsTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        async with self.Session() as session:
            session.add_all([person(1), person(2, is_blocked=True, color_tag="red"), Plan(id=1, name="پلن", price=1)])
            await session.flush()
            session.add_all([
                BotUserShop(bot_user_id=1, shop_id=SHOP, color_tag="red"),
                BotUserShop(bot_user_id=1, shop_id=OTHER_SHOP),
                UserService(bot_user_id=1, plan_id=1, pg_username="Ali_30", shop_id=SHOP),
            ])
            await session.commit()

    async def test_every_customer_has_risk_and_trust_and_a_blocked_one_leads_with_that(self) -> None:
        async with self.Session() as session:
            tags = await tags_for_ids(session, PLATFORM, [1, 2, None])
        self.assertEqual(texts(tags, 1), ["مطمئن", "اعتماد ۷۰"])
        self.assertEqual(texts(tags, 2)[0], "مسدود")
        self.assertEqual([mark.kind for mark in tags[2]], ["state", "risk", "trust"])

    async def test_the_risk_tag_of_one_shop_is_not_shown_to_another(self) -> None:
        async with self.Session() as session:
            own = await tags_for_ids(session, shop_staff(SHOP), [1])
            other = await tags_for_ids(session, shop_staff(OTHER_SHOP), [1])
        self.assertEqual(texts(own, 1), ["ریسک بالا"])
        self.assertEqual(texts(other, 1), ["مطمئن"], "the other shop sees its own tag, which nobody has set")

    async def test_a_panel_username_leads_only_to_the_viewers_own_customer(self) -> None:
        async with self.Session() as session:
            own = await tags_by_panel_username(session, shop_staff(SHOP), ["ali_30", ""])
            other = await tags_by_panel_username(session, shop_staff(OTHER_SHOP), ["ali_30"])
        self.assertEqual(list(own), ["ali_30"])
        self.assertEqual(other, {})

    async def test_staff_without_a_shop_get_no_tags(self) -> None:
        async with self.Session() as session:
            self.assertEqual(await tags_for_ids(session, {"role": "staff"}, [2]), {})
            self.assertEqual(await tags_of(session, PLATFORM, [None]), {})

    async def test_a_list_of_representatives_says_only_that_one_is_stopped(self) -> None:
        async with self.Session() as session:
            running = ResellerProfile(user_id=SHOP, is_active=True)
            stopped = ResellerProfile(user_id=OTHER_SHOP, is_active=False)
            rows = [(await session.get(BotUser, profile.user_id), profile) for profile in (running, stopped)]
            tags = await representative_tags(session, PLATFORM, rows, held=set(), switched_off=set())
            held = await representative_tags(session, PLATFORM, rows[:1], held={SHOP}, switched_off=set())
        plain = ["مطمئن", "اعتماد ۷۰"]
        self.assertEqual((texts(tags, SHOP), texts(tags, OTHER_SHOP)), (plain, ["غیرفعال", *plain]))
        self.assertEqual(texts(held, SHOP), ["غیرفعال", *plain])


class PersonTagMarkupTests(unittest.TestCase):
    def render(self, name: str, words: list[Mark] | None) -> str:
        return str(getattr(templates.env.get_template("macros.html").make_module({}), name)(words))

    def test_a_list_writes_the_first_tag_and_counts_the_rest_inside_it(self) -> None:
        html = self.render("person_tag", [Mark("مسدود", "danger"), Mark("دمو")])
        self.assertEqual(html.count("person-tag--danger"), 1)
        self.assertIn("مسدود <bdi>+۱</bdi></span>", html)
        self.assertIn('title="مسدود، دمو"', html)
        self.assertNotIn("+", self.render("person_tag", [Mark("نماینده", "")]))

    def test_a_list_always_writes_the_risk_and_the_trust_beside_the_state(self) -> None:
        risk, trust = Mark("ریسک", "warn", "risk"), Mark("اعتماد ۴۰", "warn", "trust", "۴۰")
        html = self.render("person_tag", [Mark("نماینده"), risk, trust])
        self.assertEqual(html.count('class="person-tag'), 3 + 1, "three tags and the picture of trust")
        self.assertIn('title="اعتماد ۴۰ از ۱۰۰"', html)
        self.assertNotIn("<bdi>", html)

    def test_a_blocked_customer_is_not_called_safe_beside_it(self) -> None:
        safe = Mark("مطمئن", "ok", "risk")
        self.assertIn("مطمئن", self.render("person_tag", [Mark("نماینده"), safe]))
        self.assertNotIn("مطمئن", self.render("person_tag", [Mark("مسدود", "danger"), safe]))

    def test_nobody_without_a_mark_gets_an_empty_tag(self) -> None:
        for words in ([], None):
            self.assertEqual(self.render("person_tag", words), "")
            self.assertEqual(self.render("person_tag_line", words), "")

    def test_the_card_writes_every_tag_and_escapes_it(self) -> None:
        html = self.render("person_tag_line", [Mark("مسدود", "danger"), Mark("<b>", "warn")])
        self.assertEqual(html.count('class="person-tag '), 2)
        self.assertIn("&lt;b&gt;", html)


class IdentityTagTests(unittest.TestCase):
    def test_the_edit_window_shows_the_same_tags_under_the_name(self) -> None:
        user = SimpleNamespace(full_name="علی", username="ali", telegram_id=5)
        module = templates.env.get_template("_user_identity.html").make_module({})
        html = str(module.user_identity(user, [Mark("مسدود", "danger")]))
        self.assertLess(html.index("علی"), html.index("مسدود"))
        self.assertLess(html.index("مسدود"), html.index('data-copy="5"'))


if __name__ == "__main__":
    unittest.main()
