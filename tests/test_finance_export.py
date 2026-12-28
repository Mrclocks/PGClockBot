"""Finance export: one shop's rows only, bounded, typed and formula-safe; permission and audit on the route."""

from __future__ import annotations

import io
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from openpyxl import load_workbook
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, Order, Payment, ResellerProfile, ShopStaffAction, WalletTransaction
from app.services import finance_export
from app.services.finance_export import (
    DATASETS,
    KIND_INT,
    KIND_TEXT,
    KIND_TIME,
    Column,
    csv_bytes,
    export_rows,
    parse_export_request,
    safe_cell,
    typed_row,
    xlsx_bytes,
)
from tests.postgres_support import PostgresTestCase, add_shop_users
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

NOW = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
SHOP, OTHER_SHOP, BUYER = 7, 8, 50


def _request(dataset: str = "orders", *, shop: int | None = None, start: str = "2026-11-01",
             end: str = "2026-12-02", fmt: str = "csv"):
    return parse_export_request(dataset=dataset, start=start, end=end, file_format=fmt, shop_id=shop, now=NOW)


class ParseTests(unittest.TestCase):
    def test_bad_input_is_refused_with_a_safe_message(self) -> None:
        cases = [
            {"dataset": "users"}, {"fmt": "pdf"}, {"start": "1405-01-01"}, {"start": "2026-12-02", "end": "2026-11-01"},
            {"start": "2025-01-01", "end": "2026-12-01"}, {"start": "2027-01-01", "end": "2027-01-02"},
        ]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                _request(**case)

    def test_the_last_day_is_included_and_the_name_says_the_range(self) -> None:
        request = _request(start="2026-11-01", end="2026-11-30")
        self.assertEqual(request.end - request.start, timedelta(days=30))
        self.assertEqual(request.filename, "orders-2026-11-01-2026-11-30.csv")


class CellTests(unittest.TestCase):
    def test_numbers_stay_numbers_and_text_cannot_become_a_formula(self) -> None:
        self.assertEqual(safe_cell(-5000, KIND_INT), -5000)
        self.assertEqual(safe_cell(True, KIND_INT), "True")
        for hostile in ("=HYPERLINK(\"http://x\")", "+1", "-2", "@SUM(A1)", "\t=1"):
            with self.subTest(text=hostile):
                self.assertTrue(str(safe_cell(hostile, KIND_TEXT)).startswith("'"))
        self.assertEqual(safe_cell("a\nb\r\nc", KIND_TEXT), "a b c")
        self.assertEqual(safe_cell(None, KIND_TEXT), "")
        self.assertEqual(safe_cell(datetime(2026, 3, 20, 20, 30, tzinfo=timezone.utc), KIND_TIME), "1405/01/01 00:00")

    def test_excel_file_is_right_to_left_with_typed_cells(self) -> None:
        columns = (Column("شماره", KIND_INT), Column("شرح", KIND_TEXT))
        data = xlsx_bytes("سفارش‌ها", columns, [typed_row(columns, (-12, "=1+1"))])
        sheet = load_workbook(io.BytesIO(data)).active
        self.assertTrue(sheet.sheet_view.rightToLeft)
        self.assertEqual([c.value for c in sheet[1]], ["شماره", "شرح"])
        self.assertEqual([c.value for c in sheet[2]], [-12, "'=1+1"])

    def test_csv_starts_with_a_byte_order_mark(self) -> None:
        data = csv_bytes((Column("شماره", KIND_INT),), [[1]])
        self.assertTrue(data.startswith("﻿".encode()))
        self.assertIn("شماره", data.decode("utf-8-sig"))


class ExportRowsTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        inside, outside = NOW - timedelta(days=3), NOW - timedelta(days=60)
        async with self.Session() as session:
            session.add(BotUser(id=BUYER, telegram_id=9050, referral_code="buyer", username="=cmd"))
            await session.flush()
            for order_id, shop, created in ((1, None, inside), (2, SHOP, inside), (3, OTHER_SHOP, inside),
                                            (4, SHOP, outside), (5, SHOP, inside)):
                session.add(Order(id=order_id, user_id=BUYER, amount=100_000, reseller_id=shop, status="delivered",
                                  created_at=created))
            await session.flush()
            session.add_all([
                Payment(id=1, order_id=2, user_id=BUYER, amount=100_000, status="approved", created_at=inside),
                Payment(id=2, order_id=3, user_id=BUYER, amount=100_000, status="approved", created_at=inside),
                Payment(id=3, user_id=BUYER, amount=50_000, is_wallet_topup=True, wallet_shop_id=SHOP, created_at=inside),
                WalletTransaction(user_id=BUYER, amount=-7000, balance_after=-7000, reason="خرید", reseller_id=SHOP,
                                  created_at=inside),
                WalletTransaction(user_id=BUYER, amount=9000, balance_after=9000, reason="شارژ", reseller_id=None,
                                  created_at=inside),
            ])
            await session.commit()

    async def rows(self, dataset: str, shop: int | None) -> list[tuple]:
        async with self.Session() as session:
            return [row async for row in export_rows(session, _request(dataset, shop=shop))]

    async def test_each_dataset_holds_only_the_shops_rows_in_the_range(self) -> None:
        self.assertEqual([r[0] for r in await self.rows("orders", SHOP)], [2, 5])
        self.assertEqual([r[0] for r in await self.rows("orders", None)], [1])
        self.assertEqual([r[0] for r in await self.rows("payments", SHOP)], [1, 3])
        self.assertEqual([r[0] for r in await self.rows("payments", OTHER_SHOP)], [2])
        self.assertEqual([r[5] for r in await self.rows("wallet", SHOP)], [-7000])
        self.assertEqual([r[5] for r in await self.rows("wallet", None)], [9000])

    async def test_pages_continue_by_id_and_stop_at_the_row_cap(self) -> None:
        with patch.object(finance_export, "PAGE_SIZE", 1):
            self.assertEqual([r[0] for r in await self.rows("orders", SHOP)], [2, 5])
        with patch.object(finance_export, "MAX_ROWS", 1):
            self.assertEqual([r[0] for r in await self.rows("orders", SHOP)], [2])

    async def test_a_hostile_username_is_neutralised_in_the_file(self) -> None:
        columns = DATASETS["orders"].columns
        [row] = [typed_row(columns, r) for r in await self.rows("orders", None)]
        self.assertIn("'=cmd", row)


class FinanceExportRouteTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add(BotUser(id=BUYER, telegram_id=9050, referral_code="buyer"))
            await session.flush()
            today = datetime.now(timezone.utc)
            session.add_all([
                Order(id=1, user_id=BUYER, amount=1000, reseller_id=None, status="delivered", created_at=today),
                Order(id=2, user_id=BUYER, amount=2000, reseller_id=5, status="delivered", created_at=today),
            ])
            await session.commit()
        self.day = datetime.now(finance_export.DISPLAY_ZONE).date().isoformat()

    async def export(self, session_payload: dict, dataset: str = "orders", fmt: str = "csv"):
        return await self.call(session_payload, "GET",
                               f"/finance/export?dataset={dataset}&from={self.day}&to={self.day}&format={fmt}")

    async def audit_count(self) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(func.count()).select_from(ShopStaffAction)) or 0)

    async def test_owner_gets_the_platform_rows_only_and_the_export_is_logged(self) -> None:
        response = await self.export(OWNER_SESSION)
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response.headers["content-disposition"])
        lines = response.content.decode("utf-8-sig").strip().splitlines()
        self.assertEqual([line.split(",")[0] for line in lines[1:]], ["1"])
        self.assertEqual(await self.audit_count(), 1)

    async def test_shop_without_the_export_permission_gets_nothing(self) -> None:
        shop = {**SHOP_SESSION, "permissions": ["dashboard", "orders", "payments"]}
        response = await self.export(shop)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(await self.audit_count(), 0)

    async def test_shop_with_the_permission_gets_only_its_own_rows_as_excel(self) -> None:
        perms = "dashboard,orders,finance_export"
        async with self.Session() as session:
            await session.execute(update(ResellerProfile).where(ResellerProfile.user_id == 5).values(web_permissions=perms))
            await session.commit()
        shop = {**SHOP_SESSION, "permissions": perms.split(",")}
        response = await self.export(shop, fmt="xlsx")
        self.assertEqual(response.status_code, 200)
        sheet = load_workbook(io.BytesIO(response.content)).active
        self.assertEqual([row[0].value for row in sheet.iter_rows(min_row=2)], [2])
        payments = await self.export(shop, dataset="payments")
        self.assertEqual(payments.status_code, 303, "payments need their own permission")

    async def test_bad_dates_send_back_to_the_form_with_the_reason(self) -> None:
        response = await self.call(OWNER_SESSION, "GET", "/finance/export?dataset=orders&from=x&to=y&format=csv")
        self.assertEqual(response.status_code, 303)
        self.assertIn("export=1", response.headers["location"])
        self.assertEqual(await self.audit_count(), 0)

    async def test_the_share_flow_gets_the_refusal_reason_as_json_and_nothing_is_logged(self) -> None:
        json_accept = {"accept": "application/json, */*;q=0.1"}
        bad_range = await self.call(
            OWNER_SESSION, "GET", "/finance/export?dataset=orders&from=2026-12-03&to=2026-11-01&format=csv",
            headers=json_accept,
        )
        self.assertEqual(bad_range.status_code, 400)
        self.assertEqual(bad_range.json(), {"error": "تاریخ پایان باید بعد از تاریخ شروع باشد"})
        shop = {**SHOP_SESSION, "permissions": ["dashboard", "orders", "payments"]}
        denied = await self.call(shop, "GET", "/finance/export?dataset=orders&from=x&to=y&format=csv", headers=json_accept)
        self.assertEqual(denied.status_code, 403)
        self.assertIn("error", denied.json())
        self.assertEqual(await self.audit_count(), 0)
        built = await self.call(
            OWNER_SESSION, "GET", f"/finance/export?dataset=orders&from={self.day}&to={self.day}&format=csv",
            headers=json_accept,
        )
        self.assertEqual(built.status_code, 200)
        self.assertIn("attachment", built.headers["content-disposition"])

    async def test_a_refused_export_reopens_the_form_with_the_callers_choices(self) -> None:
        refused = await self.call(
            OWNER_SESSION, "GET", "/finance/export?dataset=payments&from=2026-12-03&to=2026-11-01&format=csv",
        )
        self.assertEqual(refused.status_code, 303)
        page = await self.call(OWNER_SESSION, "GET", refused.headers["location"])
        self.assertEqual(page.status_code, 200)
        self.assertIn('name="from" value="2026-12-03"', page.text)
        self.assertIn('name="to" value="2026-11-01"', page.text)
        self.assertIn('<option value="payments" selected>', page.text)
        self.assertIn('<option value="csv" selected>', page.text)
        self.assertIn("تاریخ پایان باید بعد از تاریخ شروع باشد", page.text)

    async def test_hostile_values_sent_back_to_the_form_fall_back_to_the_defaults(self) -> None:
        page = await self.call(
            OWNER_SESSION, "GET", "/finance?export=1&dataset=%3Cx%3E&format=exe&from=%22%3E%3Cb&to=2026-13-40",
        )
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("<x>", page.text)
        self.assertNotIn('"><b', page.text)
        self.assertIn('<option value="orders" selected>', page.text)
        self.assertIn('<option value="xlsx" selected>', page.text)

    async def finance(self, payload: dict, query: str = "") -> str:
        response = await self.call(payload, "GET", f"/finance{query}")
        self.assertEqual(response.status_code, 200)
        return response.text

    async def shop_with(self, *perms: str) -> dict:
        async with self.Session() as session:
            await session.execute(update(ResellerProfile).where(ResellerProfile.user_id == 5).values(web_permissions=",".join(perms)))
            await session.commit()
        return {**SHOP_SESSION, "permissions": list(perms)}

    async def test_the_export_is_a_page_of_the_reports(self) -> None:
        for query in ("?export=1", "?settings=export"):
            page = await self.finance(OWNER_SESSION, query)
            self.assertIn("data-finance-export", page)
            self.assertRegex(page, r'<a class="page-back" href="/finance\?tab=reports"')
        self.assertIn('href="/finance?tab=reports&amp;settings=export"', await self.finance(OWNER_SESSION, "?tab=reports"))

    async def test_the_list_address_opens_the_settings_list_with_the_receipt_pages(self) -> None:
        page = await self.finance(OWNER_SESSION, "?settings=list")
        self.assertIn('<a class="hub-row" href="/receipt-reasons">', page)
        for moved in ("/trust", "/deposits"):
            self.assertNotIn(f'<a class="hub-row" href="{moved}">', page)
        self.assertNotIn("data-finance-export", page)

    async def test_an_exporter_without_shop_settings_reaches_only_the_export(self) -> None:
        shop = await self.shop_with("dashboard", "orders", "finance_export")
        self.assertIn("data-finance-export", await self.finance(shop, "?settings=export"))
        self.assertIn("settings=export", await self.finance(shop, "?tab=reports"))
        self.assertNotIn("settings=list", await self.finance(shop, "?settings=list"), "the settings are not theirs")
        page = await self.finance(shop, "?settings=payment")
        self.assertNotIn('name="s_pay_card_enabled"', page)
        self.assertNotIn('href="/receipt-reasons"', page)
        self.assertNotIn('href="/trust"', page)

    async def test_the_deposits_and_the_trust_stand_above_the_payments(self) -> None:
        page = await self.finance(OWNER_SESSION, "?tab=payments")
        for href in ("/deposits", "/trust"):
            self.assertIn(f'<a class="hub-row" href="{href}">', page)

    async def test_deposits_without_the_payments_open_from_the_reports(self) -> None:
        shop = await self.shop_with("dashboard", "orders", "deposits")
        page = await self.finance(shop, "?tab=reports")
        self.assertIn('<a class="hub-row" href="/deposits">', page)
        self.assertNotIn('href="/trust"', page)
        both = await self.shop_with("dashboard", "orders", "payments", "deposits")
        self.assertNotIn('<a class="hub-row" href="/deposits">', await self.finance(both, "?tab=reports"))
        self.assertIn('<a class="hub-row" href="/deposits">', await self.finance(both, "?tab=payments"))

    async def test_a_person_without_the_right_sees_neither_row(self) -> None:
        page = await self.finance(await self.shop_with("dashboard", "orders"), "?tab=reports")
        for href in ('href="/deposits"', 'href="/trust"', "settings=export"):
            self.assertNotIn(href, page)

    async def test_staff_without_any_section_get_no_settings_button(self) -> None:
        page = await self.finance(await self.shop_with("dashboard", "orders"), "?settings=list")
        self.assertNotIn("modal-finance-settings", page)
