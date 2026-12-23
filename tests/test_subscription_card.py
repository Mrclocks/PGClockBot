"""The status card and the page of «اشتراک من»: what it says in each state, and which action it offers."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from app.db.models import PgAdminSubscription, ResellerPlan
from app.services.billing import GB
from app.services.representative_desk import ChildCard, OwnShare
from app.services.representative_shares import Share
from app.services.reseller_package import AdminUsage, PackageChoice, PackageOverview
from app.services.subscription_card import package_card, share_card
from tests.test_billing_pages_design import SHOP, page

NOW = datetime(2026, 11, 8, 12, tzinfo=timezone.utc)


def overview(days: float | None = 20, *, status: str = "active", usage: AdminUsage | None = None) -> PackageOverview:
    plan = ResellerPlan(id=1, name="<b>نقره‌ای</b>", included_users=10, included_gb=100, duration_days=30)
    bigger = ResellerPlan(id=2, name="طلایی", included_users=0, included_gb=500, duration_days=30)
    sub = PgAdminSubscription(
        pg_username="shop", base_gb=100, base_users=10, access_status=status,
        expires_at=None if days is None else NOW + timedelta(days=days),
    )
    invoice = {"cleared_extra_gb": 0, "cleared_extra_users": 0, "carry_remaining_period": True}
    choices = [
        PackageChoice(plan, "current", {"total": 1000, **invoice}, None),
        PackageChoice(bigger, "upgrade", {"total": 5000, **invoice}, None),
    ]
    return PackageOverview(sub=sub, current=plan, generation=3, choices=choices, usage=usage)


def share(**changes: object) -> OwnShare:
    fields = {
        "principal_id": 6, "shop_id": 6, "username": "c", "name": "c", "share": Share(gb=50, users=5), "sold_gb": 30,
        "is_on": True, "is_cut": False, "is_pending": False, "is_payg": False, "has_telegram": True, "refusal": None,
    }
    return OwnShare(card=ChildCard(**{**fields, **changes}), expires_at=None)


def subscription_page(ov: PackageOverview, *, wallet: int) -> str:
    extras = {"gb_price": 10, "user_price": 0, "gb_options": [5], "user_options": []}
    return page("my_subscription.html", "/my-subscription", SHOP, wallet=wallet, unavailable="", overview=ov,
                card=package_card(ov, NOW), extras=extras)


class CardTests(unittest.TestCase):
    def test_the_colour_and_headline_follow_the_time_left(self) -> None:
        cases = (
            (overview(20), "ok", "۲۰ روز"), (overview(None), "ok", "بدون انقضا"), (overview(3), "warn", "۳ روز"),
            (overview(-1), "err", "تمام شده"), (overview(20, status="expired"), "err", "تمام شده"),
        )
        for ov, tone, headline in cases:
            with self.subTest(headline=headline, tone=tone):
                card = package_card(ov, NOW)
                self.assertEqual((card.tone, card.headline), (tone, headline))

    def test_unknown_usage_shows_the_capacity_and_no_bar(self) -> None:
        self.assertEqual(package_card(overview(), NOW).meters, [])
        html = subscription_page(overview(), wallet=0)
        self.assertIn("۱۰۰ گیگ", html)
        self.assertNotIn('role="meter"', html)

    def test_the_bars_show_use_of_the_whole_capacity(self) -> None:
        card = package_card(overview(usage=AdminUsage(users=4, used_bytes=25 * GB)), NOW)
        self.assertEqual([meter["pct"] for _label, meter in card.meters], [25.0, 40.0])

    def test_a_sub_representative_sees_what_is_left_to_sell(self) -> None:
        cases = (
            (share(), "ok", "۲۰ گیگ"), (share(sold_gb=60), "ok", "۰ گیگ"),
            (share(share=Share()), "err", "تعیین نشده"), (share(is_on=False), "err", "۲۰ گیگ"),
            (share(share=Share(), is_payg=True), "ok", "به‌اندازهٔ مصرف"),
        )
        for own, tone, headline in cases:
            with self.subTest(headline=headline, tone=tone):
                card = share_card(own)
                self.assertEqual((card.tone, card.headline), (tone, headline))


class PageTests(unittest.TestCase):
    def test_only_packages_the_wallet_covers_can_be_bought(self) -> None:
        html = subscription_page(overview(), wallet=1000)
        self.assertEqual(html.count('action="/my-subscription/renew"'), 1)
        self.assertIn('name="plan_id" value="1"', html)
        self.assertIn("۴,۰۰۰ تومان در کیف پول کم دارید".replace(",", "٬"), html.replace(",", "٬"))

    def test_an_ended_package_offers_no_extras(self) -> None:
        self.assertIn("/my-subscription/extra", subscription_page(overview(), wallet=0))
        self.assertNotIn("/my-subscription/extra", subscription_page(overview(-1), wallet=0))

    def test_a_package_name_is_escaped(self) -> None:
        self.assertNotIn("<b>نقره‌ای", subscription_page(overview(), wallet=9000))

    def test_a_shop_without_a_package_is_sent_to_its_wallet(self) -> None:
        html = page("my_subscription.html", "/my-subscription", SHOP, unavailable="دلیل", overview=None, extras=None, wallet=0)
        self.assertIn("دلیل", html)
        self.assertIn('href="/my-subscription/wallet"', html)


if __name__ == "__main__":
    unittest.main()
