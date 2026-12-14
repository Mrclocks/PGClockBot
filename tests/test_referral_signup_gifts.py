"""Invite gifts without a purchase: given once when the invited friend joins, in the inviting shop only."""

from __future__ import annotations

import asyncio
import unittest
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.db.models import BotUser, RewardGrant
from app.services.referral_gift_settings import load_settings, save_settings, settings_from_form
from app.services.referral_gifts import gift_for_signup
from app.services.users import clear_settings_cache, get_or_create_user, set_setting
from tests.test_reward_grants import BUYER, NOW, ON, REFERRER, SHOP_A, SHOP_B, GiftCase, SettingsFormTests

ON_SIGNUP = replace(ON, on_signup=True)
NEW_FRIEND_TELEGRAM_ID = 900
SHOP_REFERRER, SHOP_REFERRER_CODE = 20, "SHOPREF20"


class SignupSettingTests(unittest.TestCase):
    def test_the_form_reads_the_switch_and_leaves_it_off_when_missing(self) -> None:
        form = SettingsFormTests.form(SettingsFormTests(), on_signup="1")
        self.assertTrue(settings_from_form(form).on_signup)
        self.assertFalse(settings_from_form(SettingsFormTests.form(SettingsFormTests())).on_signup)


class SignupGiftTests(GiftCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            await save_settings(session, SHOP_A, ON_SIGNUP)

    async def signup_gift(self, user_id: int = BUYER) -> list[RewardGrant]:
        async with self.Session() as session:
            return await gift_for_signup(session, await session.get(BotUser, user_id), now=NOW)

    async def test_switch_is_saved_per_shop(self) -> None:
        async with self.Session() as session:
            self.assertTrue((await load_settings(session, SHOP_A)).on_signup)
            self.assertFalse((await load_settings(session, SHOP_B)).on_signup)

    async def test_joining_gives_each_side_its_gift_once_after_the_hold(self) -> None:
        await self.signup_gift()
        await self.signup_gift()
        grants = await self.grants()
        by_user = {g.user_id: g for g in grants}
        self.assertEqual(len(grants), 2)
        self.assertEqual((by_user[REFERRER].kind, by_user[REFERRER].amount), ("volume", 5))
        self.assertEqual((by_user[BUYER].kind, by_user[BUYER].amount), ("duration", 7))
        self.assertEqual({g.status for g in grants}, {"pending"})
        self.assertEqual({g.source_order_id for g in grants}, {None})
        self.assertEqual(by_user[REFERRER].available_at, NOW + timedelta(hours=48))
        self.assertEqual(by_user[REFERRER].expires_at, NOW + timedelta(hours=48, days=30))

    async def test_first_purchase_after_a_signup_gift_gives_nothing_more(self) -> None:
        await self.signup_gift()
        self.assertEqual(await self.gift(1), [])
        self.assertEqual(len(await self.grants()), 2)

    async def test_switched_off_joining_gives_nothing_and_the_purchase_still_does(self) -> None:
        async with self.Session() as session:
            await save_settings(session, SHOP_A, ON)
        self.assertEqual(await self.signup_gift(), [])
        self.assertEqual(len(await self.gift(1)), 2)

    async def test_the_cancellation_window_does_not_delay_a_gift_without_a_purchase(self) -> None:
        async with self.Session() as session:
            await set_setting(session, "service_cancel_window_days", "5", reseller_id=SHOP_A)
        await self.signup_gift()
        self.assertEqual((await self.grant_of(REFERRER)).available_at, NOW + timedelta(hours=48))

    async def test_another_shops_switch_gives_nothing_here(self) -> None:
        async with self.Session() as session:
            await save_settings(session, SHOP_A, ON)
            await save_settings(session, SHOP_B, ON_SIGNUP)
        self.assertEqual(await self.signup_gift(), [])

    async def test_friend_without_an_inviter_or_who_invited_themselves_gets_nothing(self) -> None:
        for referred_by_id in (None, BUYER):
            with self.subTest(referred_by_id=referred_by_id):
                async with self.Session() as session:
                    (await session.get(BotUser, BUYER)).referred_by_id = referred_by_id
                    await session.commit()
                self.assertEqual(await self.signup_gift(), [])

    async def test_inviter_monthly_cap_stops_only_the_inviters_gift(self) -> None:
        async with self.Session() as session:
            await save_settings(session, SHOP_A, replace(ON_SIGNUP, monthly_cap=1))
            session.add(RewardGrant(shop_id=SHOP_A, user_id=REFERRER, source="referral_inviter", issue_key="earlier",
                                    kind="volume", amount=5, status="applied", available_at=NOW,
                                    expires_at=NOW, created_at=NOW - timedelta(hours=1)))
            await session.commit()
        await self.signup_gift()
        self.assertEqual([(g.user_id, g.source) for g in await self.grants() if g.issue_key != "earlier"],
                         [(BUYER, "referral_invitee")])

    async def test_concurrent_calls_issue_one_gift_per_side(self) -> None:
        await asyncio.gather(*(self.signup_gift() for _ in range(4)), return_exceptions=True)
        self.assertEqual(len(await self.grants()), 2)


class RegistrationTests(GiftCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            await save_settings(session, SHOP_A, ON_SIGNUP)
            session.add(BotUser(id=SHOP_REFERRER, telegram_id=20, referral_code=SHOP_REFERRER_CODE,
                                reseller_id=SHOP_A))
            await session.commit()
        clear_settings_cache()
        config = patch("app.services.users.get_settings",
                       return_value=SimpleNamespace(admin_ids=[], bot_token="main-token"))
        config.start()
        self.addCleanup(config.stop)
        self.addCleanup(clear_settings_cache)

    async def register(self, code: str | None = SHOP_REFERRER_CODE) -> BotUser:
        async with self.Session() as session:
            return await get_or_create_user(session, NEW_FRIEND_TELEGRAM_ID, referred_by_code=code,
                                            reseller_owner_id=SHOP_A)

    async def test_joining_with_an_invite_link_gives_both_sides_their_gift(self) -> None:
        friend = await self.register()
        self.assertEqual({(g.user_id, g.source) for g in await self.grants()},
                         {(SHOP_REFERRER, "referral_inviter"), (friend.id, "referral_invitee")})

    async def test_joining_without_a_code_gives_nothing(self) -> None:
        await self.register(code=None)
        self.assertEqual(await self.grants(), [])

    async def test_a_failed_gift_does_not_stop_the_registration(self) -> None:
        failing = AsyncMock(side_effect=RuntimeError("boom"))
        with patch("app.services.referral_gifts.gift_for_signup", failing), \
                self.assertLogs("app.services.referral_gifts", "WARNING"):
            friend = await self.register()
        self.assertEqual(friend.telegram_id, NEW_FRIEND_TELEGRAM_ID)
        failing.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
