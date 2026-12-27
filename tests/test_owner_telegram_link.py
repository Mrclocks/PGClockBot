"""Binding a shop owner's real Telegram account to a shop granted to an existing PasarGuard admin."""
from __future__ import annotations

import asyncio
import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from jinja2 import ChainableUndefined
from sqlalchemy import func, select, text
from starlette.testclient import TestClient

from app.api.app import templates
from app.api.reseller_owner_link_pages import register_reseller_owner_link_pages
from app.bot.handlers.owner_telegram_link import link_owner_account
from app.db.models import (
    BotUser,
    BotUserShop,
    ChargeCode,
    ChargeCodeRedemption,
    Order,
    OrderStatus,
    OwnerTelegramLink,
    Payment,
    PgAdminOwnerAccount,
    ResellerProfile,
    RewardGrant,
    ShopPoints,
    ShopWallet,
    Ticket,
    WalletTransaction,
)
from app.services import owner_telegram_link as link
from app.services.reseller_access import load_reseller_capacity_actor
from app.services.resellers import _synthetic_telegram_id, get_or_create_pg_linked_bot_user
from app.services.users import get_or_create_user
from tests.postgres_support import PostgresTestCase, add_rows, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
SHOP = 501
OTHER_SHOP = 502
LINKED_SHOP = 503
REAL_TG = 777_000_111
OTHER_TG = 777_000_222


def _settings(admin_ids: tuple[int, ...] = ()) -> SimpleNamespace:
    return SimpleNamespace(admin_ids=list(admin_ids))


class OwnerLinkCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        patcher = patch.object(link, "get_settings", return_value=_settings())
        self.settings_mock = patcher.start()
        self.addCleanup(patcher.stop)
        async with self.Session() as session:
            await add_rows(session, [
                BotUser(id=SHOP, telegram_id=_synthetic_telegram_id("alice"), referral_code="shop-a",
                        role="reseller", full_name="PG admin alice"),
                BotUser(id=OTHER_SHOP, telegram_id=_synthetic_telegram_id("bob"), referral_code="shop-b",
                        role="reseller"),
                BotUser(id=LINKED_SHOP, telegram_id=900_000_003, referral_code="shop-c", role="reseller"),
                ResellerProfile(user_id=SHOP, is_active=True, pg_admin_username="alice", web_username="alice"),
                ResellerProfile(user_id=OTHER_SHOP, is_active=True, pg_admin_username="bob", web_username="bob"),
                ResellerProfile(user_id=LINKED_SHOP, is_active=True, web_username="carol"),
            ])
            await session.commit()

    async def issue(self, shop_id: int = SHOP, *, now: datetime | None = NOW) -> link.IssuedLink:
        async with self.Session() as session:
            return await link.issue_owner_link(session, shop_id=shop_id, now=now)

    async def redeem(self, token: str, telegram_id: int = REAL_TG, *, now: datetime = NOW) -> link.LinkedOwner:
        async with self.Session() as session:
            return await link.redeem_owner_link(
                session, token=token, telegram_id=telegram_id, username="alice_tg", full_name="Alice", now=now
            )

    async def add_account(self, user_id: int, telegram_id: int = REAL_TG, **fields) -> None:
        async with self.Session() as session:
            session.add(BotUser(id=user_id, telegram_id=telegram_id, referral_code=f"u-{user_id}",
                                role=fields.pop("role", "user"), **fields))
            await session.commit()

    async def user(self, user_id: int) -> BotUser:
        async with self.Session() as session:
            return await session.get(BotUser, user_id)

    async def link_count(self) -> int:
        async with self.Session() as session:
            return await session.scalar(select(func.count(OwnerTelegramLink.id)))


class IssueTests(OwnerLinkCase):
    async def test_a_fresh_link_fits_a_start_link_and_stores_only_its_hash(self) -> None:
        issued = await self.issue()
        self.assertRegex(issued.start_payload, link.START_PATTERN)
        self.assertLessEqual(len(issued.start_payload), 64)
        self.assertEqual(issued.expires_at, NOW + link.LINK_TTL)
        async with self.Session() as session:
            row = await session.scalar(select(OwnerTelegramLink))
        self.assertEqual(row.token_hash, link.hash_token(issued.token))
        self.assertNotIn(issued.token, row.token_hash)

    async def test_a_new_link_replaces_the_previous_one_of_that_shop(self) -> None:
        first = await self.issue()
        await self.issue()
        self.assertEqual(await self.link_count(), 1)
        with self.assertRaisesRegex(link.OwnerLinkError, "منقضی"):
            await self.redeem(first.token)

    async def test_a_shop_with_a_real_telegram_account_or_no_shop_is_refused(self) -> None:
        with self.assertRaisesRegex(link.OwnerLinkError, "از قبل"):
            await self.issue(LINKED_SHOP)
        with self.assertRaisesRegex(link.OwnerLinkError, "یافت نشد"):
            await self.issue(99_999)
        self.assertEqual(await self.link_count(), 0)

    async def test_two_owners_issuing_at_once_leave_one_working_link(self) -> None:
        first, second = await asyncio.gather(self.issue(), self.issue())
        self.assertEqual(await self.link_count(), 1)
        async with self.Session() as session:
            stored = await session.scalar(select(OwnerTelegramLink.token_hash))
        self.assertIn(stored, {link.hash_token(first.token), link.hash_token(second.token)})

    async def test_expired_links_are_purged_when_a_new_one_is_issued(self) -> None:
        await self.issue(OTHER_SHOP, now=NOW - timedelta(days=1))
        await self.issue(SHOP)
        async with self.Session() as session:
            shops = list(await session.scalars(select(OwnerTelegramLink.shop_id)))
        self.assertEqual(shops, [SHOP])


class RedeemTests(OwnerLinkCase):
    async def test_a_person_without_an_account_becomes_the_shop_owner(self) -> None:
        issued = await self.issue()
        linked = await self.redeem(issued.token)
        self.assertEqual((linked.shop_id, linked.shop_label, linked.retired_user_id), (SHOP, "alice", None))
        owner = await self.user(SHOP)
        self.assertEqual((owner.telegram_id, owner.username, owner.full_name), (REAL_TG, "alice_tg", "Alice"))
        self.assertIsNotNone(owner.join_notified_at)
        self.assertEqual(await self.link_count(), 0)

    async def test_an_empty_account_is_retired_not_deleted(self) -> None:
        await self.add_account(601)
        linked = await self.redeem((await self.issue()).token)
        self.assertEqual(linked.retired_user_id, 601)
        retired = await self.user(601)
        self.assertEqual(retired.telegram_id, link.retired_telegram_id(601))
        self.assertLess(retired.telegram_id, 0)
        self.assertIn(str(REAL_TG), retired.staff_note)
        self.assertEqual((await self.user(SHOP)).telegram_id, REAL_TG)

    async def test_an_account_the_main_bot_just_created_on_start_may_be_retired(self) -> None:
        async with self.Session() as session:
            fresh = await get_or_create_user(session, REAL_TG, username="alice_tg", full_name="Alice")
            fresh_id = int(fresh.id)
            session.add(ShopWallet(user_id=fresh_id, reseller_id=OTHER_SHOP, balance=0))
            await session.commit()
        linked = await self.redeem((await self.issue()).token)
        self.assertEqual(linked.retired_user_id, fresh_id)
        self.assertEqual((await self.user(SHOP)).telegram_id, REAL_TG)

    async def test_the_linked_account_opens_the_reseller_capacity_actions_in_the_main_bot(self) -> None:
        await self.add_account(601)
        await self.redeem((await self.issue()).token)
        async with self.Session() as session:
            me = await session.scalar(select(BotUser).where(BotUser.telegram_id == REAL_TG))
            owner_id, profile = await load_reseller_capacity_actor(session, me)
        self.assertEqual((me.id, owner_id), (SHOP, SHOP))
        self.assertEqual(profile.user_id, SHOP)

    async def test_a_second_use_of_the_same_link_is_refused(self) -> None:
        issued = await self.issue()
        await self.redeem(issued.token)
        with self.assertRaisesRegex(link.OwnerLinkError, "منقضی"):
            await self.redeem(issued.token, OTHER_TG)
        self.assertEqual((await self.user(SHOP)).telegram_id, REAL_TG)

    async def test_two_concurrent_uses_link_exactly_one_account(self) -> None:
        issued = await self.issue()
        results = await asyncio.gather(
            self.redeem(issued.token, REAL_TG), self.redeem(issued.token, OTHER_TG), return_exceptions=True
        )
        winners = [r for r in results if isinstance(r, link.LinkedOwner)]
        losers = [r for r in results if isinstance(r, link.OwnerLinkError)]
        self.assertEqual((len(winners), len(losers)), (1, 1))
        self.assertIn((await self.user(SHOP)).telegram_id, {REAL_TG, OTHER_TG})

    async def test_an_expired_or_unknown_link_is_refused(self) -> None:
        issued = await self.issue()
        with self.assertRaisesRegex(link.OwnerLinkError, "منقضی"):
            await self.redeem(issued.token, now=NOW + link.LINK_TTL)
        with self.assertRaisesRegex(link.OwnerLinkError, "منقضی"):
            await self.redeem("x" * link.TOKEN_LENGTH)
        with self.assertRaisesRegex(link.OwnerLinkError, "منقضی"):
            await self.redeem("short")
        self.assertLess((await self.user(SHOP)).telegram_id, 0)

    async def test_out_of_range_telegram_ids_are_refused(self) -> None:
        issued = await self.issue()
        for bad in (0, -5, True, 2**63):
            with self.assertRaises(link.OwnerLinkError):
                await self.redeem(issued.token, bad)
        self.assertEqual(await self.link_count(), 1)

    async def test_an_account_with_history_brings_it_along(self) -> None:
        await self.add_account(601, wallet_balance=700, points_balance=5)
        await self.add_account(602, REAL_TG + 602, referred_by_id=601)
        async with self.Session() as session:
            session.add_all([
                Order(user_id=601, amount=1000, status=OrderStatus.DELIVERED.value),
                Ticket(user_id=601, subject="help"),
                ShopWallet(user_id=601, reseller_id=OTHER_SHOP, balance=40),
                ShopPoints(user_id=601, reseller_id=OTHER_SHOP, balance=3),
                BotUserShop(bot_user_id=601, shop_id=OTHER_SHOP),
                RewardGrant(user_id=602, source_user_id=601, shop_id=0, kind="wallet", source="referral", amount=1,
                            issue_key="g1", available_at=NOW, expires_at=NOW + timedelta(days=9)),
            ])
            await session.commit()
        linked = await self.redeem((await self.issue()).token)
        self.assertEqual(linked.retired_user_id, 601)
        owner, old = await self.user(SHOP), await self.user(601)
        self.assertEqual((owner.telegram_id, owner.wallet_balance, owner.points_balance), (REAL_TG, 700, 5))
        self.assertEqual((old.wallet_balance, old.points_balance), (0, 0))
        # Links they already shared still lead to them.
        self.assertEqual((owner.referral_code, old.referral_code), ("u-601", "shop-a"))
        async with self.Session() as session:
            for model in (Order, Ticket):
                self.assertEqual(await session.scalar(select(model.user_id)), SHOP)
            for model, balance in ((ShopWallet, 40), (ShopPoints, 3)):
                self.assertEqual(await session.scalar(select(model.balance).where(model.user_id == SHOP)), balance)
                self.assertEqual(await session.scalar(select(model.balance).where(model.user_id == 601)), 0)
            self.assertEqual(await session.scalar(select(BotUserShop.bot_user_id)), SHOP)
            self.assertEqual(await session.scalar(select(RewardGrant.source_user_id)), SHOP)
            # The ledger still explains the balance: everything that came and went is on one account.
            rows = (await session.scalars(select(WalletTransaction).where(WalletTransaction.user_id == SHOP))).all()
            self.assertEqual(sum(row.amount for row in rows), 0)
        self.assertEqual((await self.user(602)).referred_by_id, SHOP)

    async def test_an_account_with_work_on_its_way_waits(self) -> None:
        await self.add_account(601, wallet_balance=700)
        async with self.Session() as session:
            session.add(Payment(id=9, user_id=601, amount=10, method="card", status="pending", receipt_file_id="r"))
            await session.commit()
        issued = await self.issue()
        with self.assertRaisesRegex(link.OwnerLinkError, "باز"):
            await self.redeem(issued.token)
        self.assertEqual(((await self.user(601)).telegram_id, (await self.user(601)).wallet_balance), (REAL_TG, 700))
        self.assertLess((await self.user(SHOP)).telegram_id, 0)
        self.assertEqual(await self.link_count(), 1)

    async def test_a_record_both_accounts_have_refuses_the_whole_move(self) -> None:
        await self.add_account(601, wallet_balance=700)
        async with self.Session() as session:
            code = ChargeCode(code="GIFT", amount=1)
            session.add(code)
            await session.flush()
            session.add_all([ChargeCodeRedemption(code_id=code.id, user_id=uid) for uid in (601, SHOP)])
            await session.commit()
        with self.assertRaisesRegex(link.OwnerLinkError, "منتقل نمی‌شود"):
            await self.redeem((await self.issue()).token)
        self.assertEqual(((await self.user(601)).telegram_id, (await self.user(601)).wallet_balance), (REAL_TG, 700))
        self.assertEqual((await self.user(SHOP)).wallet_balance, 0)

    async def test_another_shop_owner_admin_or_blocked_account_is_refused(self) -> None:
        issued = await self.issue()
        with self.assertRaisesRegex(link.OwnerLinkError, "ادمین یا نماینده"):
            await self.redeem(issued.token, 900_000_003)
        self.assertEqual((await self.user(LINKED_SHOP)).telegram_id, 900_000_003)

        await self.add_account(607, OTHER_TG, is_blocked=True)
        with self.assertRaisesRegex(link.OwnerLinkError, "مسدود"):
            await self.redeem(issued.token, OTHER_TG)

        self.settings_mock.return_value = _settings(admin_ids=(REAL_TG,))
        with self.assertRaisesRegex(link.OwnerLinkError, "ادمین یا نماینده"):
            await self.redeem(issued.token, REAL_TG)
        self.assertLess((await self.user(SHOP)).telegram_id, 0)

    async def test_a_link_binds_only_its_own_shop(self) -> None:
        await self.issue(OTHER_SHOP)
        issued = await self.issue(SHOP)
        await self.redeem(issued.token)
        self.assertEqual((await self.user(SHOP)).telegram_id, REAL_TG)
        self.assertEqual((await self.user(OTHER_SHOP)).telegram_id, _synthetic_telegram_id("bob"))
        async with self.Session() as session:
            shops = list(await session.scalars(select(OwnerTelegramLink.shop_id)))
        self.assertEqual(shops, [OTHER_SHOP])

    async def test_a_shop_already_linked_meanwhile_is_not_relinked(self) -> None:
        issued = await self.issue()
        async with self.Session() as session:
            owner = await session.get(BotUser, SHOP)
            owner.telegram_id = OTHER_TG
            await session.commit()
        with self.assertRaisesRegex(link.OwnerLinkError, "از قبل"):
            await self.redeem(issued.token)
        self.assertEqual((await self.user(SHOP)).telegram_id, OTHER_TG)


class RegrantTests(OwnerLinkCase):
    async def revoke(self, shop_id: int = SHOP) -> None:
        async with self.Session() as session:
            profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == shop_id))
            await session.delete(profile)
            (await session.get(BotUser, shop_id)).role = "user"
            await session.commit()

    async def owner_for(self, pg_username: str) -> BotUser:
        async with self.Session() as session:
            return await get_or_create_pg_linked_bot_user(session, pg_username)

    async def test_linking_remembers_the_owner_account_of_the_pasarguard_admin(self) -> None:
        await self.redeem((await self.issue()).token)
        async with self.Session() as session:
            rows = (await session.execute(select(PgAdminOwnerAccount.pg_username, PgAdminOwnerAccount.bot_user_id))).all()
        self.assertEqual(rows, [("alice", SHOP)])

    async def test_a_grant_after_a_revoke_reuses_the_linked_account_and_shop(self) -> None:
        await self.redeem((await self.issue()).token)
        await self.revoke()
        owner = await self.owner_for("Alice")
        self.assertEqual((owner.id, owner.telegram_id), (SHOP, REAL_TG))
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(func.count(BotUser.id)).where(BotUser.telegram_id < 0)), 1)

    async def test_an_unlinked_shop_keeps_the_internal_id_lookup(self) -> None:
        await self.revoke(OTHER_SHOP)
        owner = await self.owner_for("bob")
        self.assertEqual((owner.id, owner.telegram_id), (OTHER_SHOP, _synthetic_telegram_id("bob")))

    async def test_an_account_that_owns_another_shop_or_became_bot_admin_is_not_reused(self) -> None:
        await self.redeem((await self.issue()).token)
        await self.revoke()
        self.settings_mock.return_value = _settings(admin_ids=(REAL_TG,))
        with patch("app.services.owner_telegram_link.get_settings", self.settings_mock):
            async with self.Session() as session:
                self.assertIsNone(await link.linked_owner_for_pg_admin(session, "alice"))
        self.settings_mock.return_value = _settings()
        async with self.Session() as session:
            session.add(ResellerProfile(user_id=SHOP, is_active=True, pg_admin_username="zed", web_username="zed"))
            await session.commit()
        async with self.Session() as session:
            self.assertIsNone(await link.linked_owner_for_pg_admin(session, "alice"))


class HandlerTests(OwnerLinkCase):
    async def send(self, payload: str, *, user_id: int = REAL_TG, reseller_bot: bool = False) -> AsyncMock:
        message = SimpleNamespace(
            from_user=SimpleNamespace(id=user_id, username="alice_tg", full_name="<b>Alice</b>"),
            answer=AsyncMock(),
        )
        async with self.Session() as session:
            await link_owner_account(message, SimpleNamespace(args=payload), session, is_reseller_bot=reseller_bot)
        return message.answer

    async def test_the_main_bot_links_the_sender_and_confirms_in_plain_text(self) -> None:
        issued = await self.issue(now=None)
        answer = await self.send(issued.start_payload)
        self.assertIn("alice", answer.await_args.args[0])
        self.assertNotIn("parse_mode", answer.await_args.kwargs)
        self.assertEqual((await self.user(SHOP)).telegram_id, REAL_TG)

    async def test_a_shop_bot_never_links(self) -> None:
        issued = await self.issue(now=None)
        answer = await self.send(issued.start_payload, reseller_bot=True)
        self.assertEqual(answer.await_args.args, (link.MAIN_BOT_ONLY,))
        self.assertLess((await self.user(SHOP)).telegram_id, 0)
        self.assertEqual(await self.link_count(), 1)

    async def test_a_refusal_is_shown_as_its_safe_text(self) -> None:
        answer = await self.send(f"{link.START_PREFIX}{'y' * link.TOKEN_LENGTH}")
        self.assertEqual(answer.await_args.args, (link.LINK_EXPIRED,))


class PageTests(unittest.TestCase):
    def client(self, issue: AsyncMock) -> tuple[TestClient, MagicMock]:
        app = FastAPI()
        render = MagicMock(return_value=HTMLResponse("ok"))

        async def require_admin() -> dict:
            return {"role": "admin"}

        async def get_db():
            yield MagicMock()

        with patch("app.api.reseller_owner_link_pages.issue_owner_link", issue):
            register_reseller_owner_link_pages(app, render=render, require_admin=require_admin, get_db=get_db)
        return TestClient(app), render

    def test_the_owner_sees_the_link_and_the_start_command_once(self) -> None:
        issued = link.IssuedLink(token="t" * link.TOKEN_LENGTH, expires_at=NOW)
        issue = AsyncMock(return_value=issued)
        with patch("app.api.reseller_owner_link_pages.issue_owner_link", issue), \
                patch("app.api.reseller_owner_link_pages.platform_bot_username", return_value="pg_main_bot"):
            client, render = self.client(issue)
            response = client.post(f"/resellers/{SHOP}/owner-telegram-link")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(issue.await_args.kwargs["shop_id"], SHOP)
        ctx = render.call_args.args[2]
        self.assertEqual(ctx["link_url"], f"https://t.me/pg_main_bot?start={issued.start_payload}")
        self.assertEqual(ctx["start_command"], f"/start {issued.start_payload}")

    def test_the_link_page_is_never_cached_and_ids_are_range_checked(self) -> None:
        issue = AsyncMock(return_value=link.IssuedLink(token="t" * link.TOKEN_LENGTH, expires_at=NOW))
        with patch("app.api.reseller_owner_link_pages.issue_owner_link", issue), \
                patch("app.api.reseller_owner_link_pages.platform_bot_username", return_value="b_bot"):
            client, _render = self.client(issue)
            self.assertEqual(client.post(f"/resellers/{SHOP}/owner-telegram-link").headers["cache-control"], "no-store")
            for bad in ("0", "-1", str(2**31), "x"):
                self.assertEqual(client.post(f"/resellers/{bad}/owner-telegram-link").status_code, 422)
        self.assertEqual(issue.await_count, 1)

    def test_without_a_bot_username_only_the_command_is_offered(self) -> None:
        issue = AsyncMock(return_value=link.IssuedLink(token="t" * link.TOKEN_LENGTH, expires_at=NOW))
        with patch("app.api.reseller_owner_link_pages.issue_owner_link", issue), \
                patch("app.api.reseller_owner_link_pages.platform_bot_username", return_value=""):
            client, render = self.client(issue)
            client.post(f"/resellers/{SHOP}/owner-telegram-link")
        self.assertIsNone(render.call_args.args[2]["link_url"])

    def test_a_refusal_returns_to_the_edit_modal_with_its_text(self) -> None:
        issue = AsyncMock(side_effect=link.OwnerLinkError(link.ALREADY_LINKED))
        with patch("app.api.reseller_owner_link_pages.issue_owner_link", issue):
            client, render = self.client(issue)
            response = client.post(f"/resellers/{LINKED_SHOP}/owner-telegram-link", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers["location"].startswith(f"/resellers?edit={LINKED_SHOP}&err="))
        render.assert_not_called()

    def test_a_non_owner_is_stopped_by_the_owner_guard(self) -> None:
        app = FastAPI()
        issue = AsyncMock()

        async def require_admin() -> dict:
            from fastapi import HTTPException

            raise HTTPException(status_code=403)

        async def get_db():
            yield MagicMock()

        with patch("app.api.reseller_owner_link_pages.issue_owner_link", issue):
            register_reseller_owner_link_pages(app, render=MagicMock(), require_admin=require_admin, get_db=get_db)
            response = TestClient(app).post(f"/resellers/{SHOP}/owner-telegram-link")
        self.assertEqual(response.status_code, 403)
        issue.assert_not_awaited()


def _render(name: str, **ctx: object) -> str:
    env = templates.env.overlay(undefined=ChainableUndefined)
    request = SimpleNamespace(query_params={}, url=SimpleNamespace(path="/resellers"), cookies={})
    return env.get_template(name).render(request=request, staff={"role": "admin"}, path="/resellers",
                                         csrf_token="csrf-1", **ctx)


class TemplateTests(unittest.TestCase):
    def edit_body(self, *, needs_link: bool) -> str:
        return _render("_reseller_edit_body.html", user=SimpleNamespace(id=SHOP, telegram_id=-5, role="reseller"),
                       profile=SimpleNamespace(is_active=True, share_pg_panel_url=False),
                       needs_owner_link=needs_link, feature_perms=[], selected_perms=set(), pg_roles=[])

    def test_the_edit_modal_offers_the_link_only_for_an_unlinked_owner(self) -> None:
        action = f'action="/resellers/{SHOP}/owner-telegram-link"'
        shown = self.edit_body(needs_link=True)
        self.assertIn(action, shown)
        self.assertIn('name="csrf_token" value="csrf-1"', shown)
        self.assertIn("data-confirm=", shown)
        self.assertNotIn(action, self.edit_body(needs_link=False))

    def test_the_link_page_shows_both_ways_and_escapes_them(self) -> None:
        html = _render("reseller_owner_link.html", shop_id=SHOP, link_url='https://t.me/b?start="x"<y>',
                       start_command="/start olink_<z>", ttl_minutes=15)
        self.assertIn("https://t.me/b?start=&#34;x&#34;&lt;y&gt;", html)
        self.assertIn("/start olink_&lt;z&gt;", html)
        self.assertNotIn("<y>", html)
        self.assertIn(f"/resellers?edit={SHOP}", html)

    def test_without_a_link_the_page_offers_only_the_command(self) -> None:
        html = _render("reseller_owner_link.html", shop_id=SHOP, link_url=None,
                       start_command="/start olink_abc", ttl_minutes=15)
        self.assertNotIn('id="owner-link"', html)
        self.assertIn('id="owner-cmd"', html)


class OwnerLinkMigrationTests(unittest.TestCase):
    def test_upgrade_twice_then_downgrade(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "owner_link_migration", ROOT / "alembic/versions/0178_owner_telegram_links.py"
        )
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE bot_users (id SERIAL PRIMARY KEY)"))
            conn.execute(text("INSERT INTO bot_users (id) VALUES (1)"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                conn.execute(text("INSERT INTO owner_telegram_links (shop_id, token_hash, expires_at) "
                                  "VALUES (1, 'h', now())"))
                conn.execute(text("INSERT INTO pg_admin_owner_accounts (pg_username, bot_user_id) VALUES ('a', 1)"))
                migration.downgrade()
                migration.downgrade()
            tables = [r[0] for r in conn.execute(text(
                "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")).all()]
            self.assertNotIn("owner_telegram_links", tables)
            self.assertNotIn("pg_admin_owner_accounts", tables)
            self.assertEqual(conn.execute(text("SELECT count(*) FROM bot_users")).scalar(), 1)
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
