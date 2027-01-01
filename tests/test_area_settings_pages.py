"""The settings of finance and support are pages: a list of the sections the role may open, and one page per section
with a way back to the list (DESIGN_SYSTEM.md §6-2)."""

from __future__ import annotations

import re
import unittest

from starlette.requests import Request

from app.api.app import templates


def _render(name: str, query: str = "", **ctx: object) -> str:
    request = Request({"type": "http", "method": "GET", "path": "/", "query_string": query.encode(), "headers": []})
    return templates.env.get_template(name).render(request=request, csrf_token="t", **ctx)


def rows(html: str) -> list[str]:
    return re.findall(r'<a class="hub-row" href="([^"]+)"', html)


def title(html: str) -> str:
    return re.search(r"<h1[^>]*>([^<]*)</h1>", html).group(1)


def back(html: str) -> str:
    return re.search(r'<a class="page-back" href="([^"]+)"', html).group(1).replace("&amp;", "&")


HERE = "/finance?tab=orders&amp;settings="


class FinanceSettingsPageTests(unittest.TestCase):
    def finance(self, open_settings: str = "list", **perms: object) -> str:
        ctx = {"can_finance_settings": True, "can_pending_orders": False, **perms}
        return _render("_finance_settings.html", finance_tab="orders", open_finance_settings=open_settings, values={}, **ctx)

    def test_a_role_with_every_section_opens_on_the_list(self) -> None:
        html = self.finance(can_pending_orders=True)
        self.assertEqual(rows(html), [HERE + "payment", HERE + "cleanup"])
        self.assertEqual((title(html), back(html)), ("تنظیمات مالی", "/finance?tab=orders"))

    def test_a_named_section_opens_directly_with_its_title_and_way_back(self) -> None:
        html = self.finance("cleanup", can_pending_orders=True)
        self.assertEqual(rows(html), [])
        self.assertEqual((title(html), back(html)), ("پاکسازی", "/finance?tab=orders&settings=list"))

    def test_a_section_the_role_lacks_has_no_row_and_cannot_be_opened(self) -> None:
        html = self.finance("billing", can_pending_orders=True)
        self.assertEqual(rows(html), [HERE + "payment", HERE + "cleanup"])

    def test_a_single_section_shows_without_a_list(self) -> None:
        html = self.finance(payment_settings_action="/settings?tab=payment", payment_tab_groups=[], payment_groups={})
        self.assertEqual(rows(html), [])
        self.assertEqual((title(html), back(html)), ("تنظیمات مالی", "/finance?tab=orders"))

    def test_a_section_with_its_own_page_is_a_link_in_the_list(self) -> None:
        html = self.finance(can_receipt_reasons=True)
        self.assertEqual(rows(html), [HERE + "payment", "/receipt-reasons"])

    def test_the_receipt_service_follows_automatic_card_approval_for_the_owner_only(self) -> None:
        name = "تأیید خودکار کارت به کارت"
        groups = {name: [("pay_card_auto_enabled", "روشن", "toggle")], "رسیدها": [("receipt_accepts", "رسید", "text")]}
        form = dict(payment_settings_action="/settings?tab=payment", payment_tab_groups=list(groups), payment_groups=groups)
        html = self.finance("payment", can_receipt_verifier=True, **form)
        self.assertEqual(rows(html), ["/receipt-verifier"])
        self.assertLess(html.index(name), html.index("/receipt-verifier"))
        self.assertLess(html.index("/receipt-verifier"), html.index('name="s_receipt_accepts"'))
        self.assertEqual(rows(self.finance("payment", **form)), [])
        self.assertNotIn("/receipt-verifier", rows(self.finance(can_receipt_verifier=True)))

    def test_a_role_with_only_a_linked_section_still_gets_the_list(self) -> None:
        html = self.finance("reasons", can_finance_settings=False, can_receipt_reasons=True)
        self.assertEqual(rows(html), ["/receipt-reasons"])


class SupportSettingsPageTests(unittest.TestCase):
    def supports(self, query: str) -> str:
        return _render("_support_settings.html", query, open_supports_modal=True, values={}, support_text_tab_groups=[],
                       support_text_groups={}, support_contacts=[], support_contacts_json="[]")

    def test_the_list_leads_to_every_section_and_a_section_leads_back(self) -> None:
        listing = self.supports("supports=1")
        sections = ["contacts", "text", "canned", "categories", "rules"]
        self.assertEqual(rows(listing), [f"/tickets?supports=1&amp;stab={key}" for key in sections])
        self.assertEqual((title(listing), back(listing)), ("تنظیمات پشتیبانی", "/tickets"))
        section = self.supports("supports=1&stab=text")
        self.assertEqual((title(section), back(section), rows(section)), ("متن پشتیبانی", "/tickets?supports=1", []))

    def test_an_unknown_section_name_falls_back_to_the_list(self) -> None:
        html = self.supports('supports=1&stab="><script>')
        self.assertEqual(len(rows(html)), 5)
        self.assertNotIn("<script>", html)


if __name__ == "__main__":
    unittest.main()
