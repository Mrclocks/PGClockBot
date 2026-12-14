"""Staff notices state each fact once: no row repeats the title, the plan name or another row."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.db.models import BotUser, Order, Plan, ServiceAddonPack
from app.services.entry_approval_notify import request_card
from app.services.notifications import (
    _pack_row,
    notify_auto_approve,
    notify_new_order,
    notify_new_subscription,
    notify_pending_approval,
)
from app.services.trial_notify import trial_claimed_card

BUYER = SimpleNamespace(id=3, username="amu", full_name="Amu <b>S</b>", telegram_id=411114812)


def _session(rows: dict) -> AsyncMock:
    session = AsyncMock()
    session.get = AsyncMock(side_effect=lambda model, pk: rows.get(model))
    return session


def _order(note: str = "", **extra) -> SimpleNamespace:
    fields = dict(
        id=916, plan_id=9, note=note, quantity=1, payment_method="card", user_id=3,
        amount=160000, reseller_id=None, service_id=None, status="delivered",
    )
    return SimpleNamespace(**{**fields, **extra})


def _payment(order: SimpleNamespace) -> SimpleNamespace:
    return SimpleNamespace(
        id=898, amount=160000, is_wallet_topup=False, order_id=order.id, user_id=3,
        receipt_file_id=None, method="card", wallet_shop_id=None, status="approved",
    )


class NoticeTextCase(unittest.IsolatedAsyncioTestCase):
    async def render(self, notify, *args, **kwargs) -> str:
        dispatch = AsyncMock(return_value=1)
        with patch("app.services.notifications._dispatch_dual_notify", dispatch), \
             patch("app.services.notifications._shop_may_void", AsyncMock(return_value=False)), \
             patch("app.services.notifications.order_service_labels", AsyncMock(return_value=["svc_1"])):
            await notify(*args, **kwargs)
        return dispatch.await_args.args[3]


class PaymentRowsTests(NoticeTextCase):
    async def test_receipt_shares_reference_and_amount_rows(self) -> None:
        order = _order()
        session = _session({BotUser: BUYER, Order: order, Plan: SimpleNamespace(id=9, name="20 گیگ 30 روزه")})
        text = await self.render(notify_pending_approval, None, session, _payment(order), None)
        self.assertIn("<b>پرداخت:</b> #898 · سفارش #916", text)
        self.assertIn(" · کارت به کارت", text)
        self.assertIn("<b>کاربر:</b> Amu &lt;b&gt;S&lt;/b&gt;", text)
        self.assertEqual(text.count("@amu"), 1, "the username is shown once, on its own copyable row")
        self.assertIn("<b>آیدی:</b> <code>411114812</code>", text)
        for repeated in ("بابت", "حجم پلن", "مدت پلن", "روش", "<b>سفارش:</b>"):
            self.assertNotIn(repeated, text)

    async def test_auto_approval_does_not_restate_its_title(self) -> None:
        order = _order()
        session = _session({BotUser: BUYER, Order: order, Plan: SimpleNamespace(id=9, name="پلن")})
        text = await self.render(notify_auto_approve, None, session, _payment(order))
        self.assertIn("تأیید خودکار", text)
        self.assertNotIn("نتیجه", text)
        self.assertNotIn("خودکار تأیید شد", text)


class VolumePurchaseTests(NoticeTextCase):
    def rows(self, pack_name: str) -> dict:
        pack = SimpleNamespace(id=1, name=pack_name, kind="volume", amount=10, owner_reseller_id=None)
        return {BotUser: BUYER, ServiceAddonPack: pack}

    async def test_delivered_volume_notice_names_the_pack_once(self) -> None:
        order = _order("svc_addon:1:10:volume:10", service_id=10)
        text = await self.render(
            notify_new_subscription, None, _session(self.rows("10 گیگ")), order=order, user_tg_id=None
        )
        self.assertIn("افزایش حجم", text)
        self.assertEqual(text.count("افزایش حجم"), 1, "the title already names the kind")
        self.assertEqual(text.count("10 گیگ"), 1)
        self.assertNotIn("مقدار افزایش", text)
        self.assertNotIn("بابت", text)
        self.assertIn(" · کارت به کارت", text)

    async def test_new_order_keeps_the_kind_under_its_generic_title(self) -> None:
        order = _order("svc_addon:1:10:volume:10", service_id=10)
        text = await self.render(notify_new_order, None, _session(self.rows("بسته طلایی")), order=order, user_tg_id=None)
        self.assertIn("<b>نوع:</b> افزایش حجم", text)
        self.assertIn("<b>بسته:</b> بسته طلایی · 10 گیگ", text)

    def test_pack_name_that_states_the_amount_is_not_repeated(self) -> None:
        self.assertEqual(_pack_row("۱۰ گیگ", "10 گیگ").value, "۱۰ گیگ")
        self.assertEqual(_pack_row("بسته طلایی", "10 گیگ").value, "بسته طلایی · 10 گیگ")
        self.assertEqual(_pack_row("بسته", "").value, "بسته")


class OtherNoticeTests(unittest.TestCase):
    def test_trial_notice_uses_the_shared_identity_rows(self) -> None:
        text = trial_claimed_card(user=BotUser(**{k: v for k, v in vars(BUYER).items() if k != "id"}),
                                  plan_name="تست", order_id=917).text()
        self.assertIn("<b>کاربر:</b> Amu &lt;b&gt;S&lt;/b&gt;", text)
        self.assertEqual(text.count("@amu"), 1)
        self.assertEqual(text.count("411114812"), 1)
        self.assertNotIn("<b>نام:</b>", text)

    def test_entry_request_does_not_repeat_the_name(self) -> None:
        user = BotUser(full_name="Sara", username="sara", telegram_id=555)
        text = request_card(user, shop_key=0).text()
        self.assertEqual(text.count("Sara"), 1)
        self.assertEqual(text.count("555"), 1)


if __name__ == "__main__":
    unittest.main()
