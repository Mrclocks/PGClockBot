"""Orders, payments and the sales report in the Mini App: paging, search, voiding once, and the numbers."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from app.db.models import Order, Payment
from app.services.pasarguard import PasarGuardError
from tests.test_miniapp_staff_customers import ADMIN, CUSTOMER, OWNER, MiniAppStaffCase


class ListTests(MiniAppStaffCase):
    async def test_orders_are_searched_paged_and_kept_to_one_customer(self) -> None:
        self.session.add_all([Order(id=40 + i, user_id=CUSTOMER, plan_id=50, amount=1_000 + i, status="delivered", reseller_id=OWNER) for i in range(3)])
        await self.session.commit()
        self.assertEqual(await self.ids("orders?q=1002"), [42])
        self.assertEqual(await self.ids(f"orders?customer={CUSTOMER}"), [42, 41, 40, 20])
        with patch("app.services.miniapp_finance.PAGE_SIZE", 2):
            first = (await self.get("orders")).json()
            self.assertEqual(([item["id"] for item in first["items"]], first["has_more"]), ([42, 41], True))
            self.assertEqual((await self.get("orders?before=41")).json()["has_more"], False)

    async def test_the_first_page_says_how_many_there_are(self) -> None:
        self.session.add_all([Order(id=40 + i, user_id=CUSTOMER, plan_id=50, amount=1_000 + i, status="delivered", reseller_id=OWNER) for i in range(3)])
        await self.session.commit()
        with patch("app.services.miniapp_finance.PAGE_SIZE", 2):
            self.assertEqual((await self.get("orders")).json()["total"], 4)
            self.assertIsNone((await self.get("orders?before=41")).json()["total"], "a later page does not count again")
        self.assertEqual((await self.get("orders?q=1002")).json()["total"], 1)
        self.assertEqual((await self.get("payments")).json()["total"], len(await self.ids("payments")))

    async def test_an_order_paid_without_a_service_is_called_stuck_as_in_the_panel(self) -> None:
        self.session.add_all([
            Order(id=40, user_id=CUSTOMER, amount=1, status="paid", reseller_id=OWNER),
            Order(id=41, user_id=CUSTOMER, amount=1, status="awaiting_receipt", reseller_id=OWNER),
            Order(id=42, user_id=CUSTOMER, amount=1, status="cancelled", reseller_id=OWNER),
        ])
        await self.session.commit()
        orders = {item["id"]: item for item in (await self.get("orders")).json()["items"]}
        self.assertEqual(orders[40]["status"], "گیرکرده")
        self.assertEqual((orders[41]["tone"], orders[42]["tone"]), ("warn", "danger"))

    async def test_a_usual_ending_has_no_tone_and_a_problem_has(self) -> None:
        self.session.add_all([
            Order(id=40, user_id=CUSTOMER, amount=1, status="rejected", reseller_id=OWNER),
            Payment(id=41, user_id=CUSTOMER, amount=5_000, status="approved", method="card", is_wallet_topup=True, wallet_shop_id=OWNER),
        ])
        await self.session.commit()
        orders = {item["id"]: item for item in (await self.get("orders")).json()["items"]}
        self.assertEqual((orders[20]["tone"], orders[40]["tone"]), ("", "danger"))
        self.assertEqual((orders[20]["subject"], orders[20]["method"]), ("Month", "کارت به کارت"))
        payments = {item["id"]: item for item in (await self.get("payments")).json()["items"]}
        self.assertEqual((payments[41]["subject"], payments[41]["can_void"]), ("شارژ کیف پول", True))


class VoidTests(MiniAppStaffCase):
    async def test_a_payment_is_voided_once_and_the_money_goes_back_once(self) -> None:
        with (
            patch("app.services.payment_voids._disable_panel_services", AsyncMock()),
            patch("app.services.payment_voids.notify_payer", AsyncMock()) as notify,
        ):
            self.assertEqual((await self.post("payments/30/void", reason="")).status_code, 400)
            order = await self.session.get(Order, 20)
            order.service_id = 70
            await self.session.commit()
            for _ in range(2):
                answer = await self.post("payments/30/void", reason="a mistake", refund=True)
                self.assertEqual((answer.status_code, answer.json()), (200, {"state": "ابطال شد"}), answer.text)
        self.assertEqual(await self.purse(), 100_000)
        notify.assert_awaited_once()
        item = (await self.get("payments")).json()["items"][0]
        self.assertEqual((item["status"], item["can_void"]), ("ابطال‌شده", False))


    async def test_a_void_the_panel_did_not_answer_is_finished_later_with_the_same_choices(self) -> None:
        order = await self.session.get(Order, 20)
        order.service_id = 70
        await self.session.commit()
        stop = AsyncMock(side_effect=[PasarGuardError("timeout"), None])
        with (
            patch("app.services.payment_voids._disable_panel_services", stop),
            patch("app.services.payment_voids.notify_payer", AsyncMock()),
        ):
            await self.post("payments/30/void", reason="a mistake", refund=True)
            self.assertEqual(await self.purse(), 0)
            item = (await self.get("payments")).json()["items"][0]
            self.assertEqual((item["can_void"], item["open_void"]), (True, {"reason": "a mistake", "refund": True}))
            answer = await self.post("payments/30/void", **item["open_void"])
            self.assertEqual(answer.status_code, 200, answer.text)
        self.assertEqual(await self.purse(), 100_000)
        self.assertIsNone((await self.get("payments")).json()["items"][0]["open_void"])


class ReportTests(MiniAppStaffCase):
    async def test_the_report_counts_this_shop_against_the_time_before(self) -> None:
        now = datetime.now(timezone.utc)
        self.session.add_all([
            Order(id=40, user_id=CUSTOMER, amount=50_000, status="delivered", reseller_id=OWNER, created_at=now - timedelta(days=8)),
            Order(id=41, user_id=CUSTOMER, amount=25_000, status="delivered", reseller_id=OWNER, payment_method="wallet", note="renew:70"),
            Order(id=42, user_id=CUSTOMER, amount=99_000, status="cancelled", reseller_id=OWNER),
        ])
        await self.session.commit()
        week = (await self.get("report?period=week")).json()
        self.assertEqual((week["revenue"], week["delivered"], week["avg_order"], week["change_pct"]), (125_000, 2, 62_500, 150))
        self.assertEqual(week["orders"], 3, "a cancelled order was registered too")
        self.assertEqual({row["label"]: row["amount"] for row in week["methods"]}, {"کارت به کارت": 100_000, "کیف پول": 25_000})
        self.assertEqual({row["method"]: row["share_pct"] for row in week["methods"]}, {"card": 80, "wallet": 20})
        day = (await self.get("report?period=day")).json()
        self.assertEqual((day["revenue"], day["change_pct"], len(day["days"])), (125_000, 150, 7), "one day is told beside its week")
        month = (await self.get("report?period=month")).json()
        self.assertEqual((month["revenue"], len(month["days"])), (175_000, 30))
        self.caller = ADMIN
        self.assertEqual((await self.get("report")).json()["revenue"], 0)


del MiniAppStaffCase

if __name__ == "__main__":
    unittest.main()
