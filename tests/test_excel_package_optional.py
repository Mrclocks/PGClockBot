"""Without the Excel package the service still starts and says why an Excel file cannot be made."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from unittest import mock

from app.services import finance_export, finance_monthly_report
from app.services.finance_export import EXCEL_UNAVAILABLE, parse_export_request, xlsx_bytes

NOW = datetime(2026, 6, 1, 6, 0, tzinfo=timezone.utc)


def _request(file_format: str):
    return parse_export_request(
        dataset="orders", start="2026-05-01", end="2026-05-31", file_format=file_format, shop_id=None, now=NOW,
    )


class ExcelPackageMissingTests(unittest.TestCase):
    def test_excel_export_is_refused_with_a_safe_message_and_csv_still_works(self) -> None:
        with mock.patch.object(finance_export, "excel_available", return_value=False):
            with self.assertRaisesRegex(ValueError, EXCEL_UNAVAILABLE):
                _request("xlsx")
            self.assertEqual(_request("csv").file_format, "csv")

    def test_building_a_workbook_without_the_package_raises_the_safe_message(self) -> None:
        with mock.patch.dict(sys.modules, {"openpyxl": None}):
            with self.assertRaisesRegex(ValueError, EXCEL_UNAVAILABLE):
                xlsx_bytes("سفارش‌ها", [], [])

    def test_with_the_package_an_excel_file_is_built(self) -> None:
        self.assertTrue(xlsx_bytes("سفارش‌ها", [], []).startswith(b"PK"))


class MonthlyReportWaitsForThePackageTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_month_is_claimed_while_the_package_is_missing(self) -> None:
        with mock.patch.object(finance_monthly_report, "excel_available", return_value=False), \
                mock.patch.object(finance_monthly_report, "_platform") as platform, \
                mock.patch.object(finance_monthly_report, "claim_month") as claim:
            await finance_monthly_report.deliver_monthly_reports(mock.AsyncMock(), mock.Mock(), now=NOW)
        platform.assert_not_called()
        claim.assert_not_called()


if __name__ == "__main__":
    unittest.main()
