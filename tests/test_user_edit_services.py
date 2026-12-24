"""The customer's services in the edit modal: volume bar, facts, link buttons and the closing risky actions."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from app.db.models import UserService
from app.services.bot_user_admin import _snapshot_from_panel

GB = 1024**3


def _render(*, data_limit: int | None, can_delete: bool = True, can_hold: bool = True, can_update: bool = False) -> str:
    from app.api.app import templates

    service = UserService(id=15, bot_user_id=2, pg_user_id=501, pg_username="vip_15", shop_id=None)
    info = {
        "id": 501, "username": "vip_15", "status": "active", "used_traffic": 5 * GB, "data_limit": data_limit,
        "subscription_url": "https://sub.example/s/abc",
    }
    snapshot = _snapshot_from_panel(service, None, info)
    user = SimpleNamespace(
        id=2, role="user", telegram_id=1, username="ali", first_name="علی", wallet_balance=0, points=0,
        is_blocked=False, created_at=None,
    )
    page = templates.env.get_template("_user_edit_body.html").render(
        user=user, csrf_token="t", can_view_services=True, services=[snapshot], plans=[], can_pg_delete=can_delete,
        can_hold_services=can_hold, can_pg_update=can_update,
    )
    return page.split('id="user-services"')[1].split("</details>")[0]


class UserEditServiceCardTests(unittest.TestCase):
    def test_volume_is_one_bar_with_the_used_share_and_remainder(self) -> None:
        card = _render(data_limit=20 * GB)
        self.assertIn('aria-valuenow="25"', card)
        self.assertIn("مانده <bdi>۱۵ گیگ</bdi>", card)

    def test_unlimited_volume_shows_the_amount_used_without_a_bar(self) -> None:
        card = _render(data_limit=None)
        self.assertNotIn('role="meter"', card)
        self.assertIn("نامحدود", card)
        self.assertIn("۵ گیگ مصرف", card)

    def test_switching_off_and_deleting_share_the_last_row(self) -> None:
        card = _render(data_limit=None, can_update=True)
        actions = card.split('class="svc-item-actions"')[1]
        self.assertIn('aria-label="غیرفعال‌سازی سرویس"', actions)
        self.assertIn('form="svc-15-delete"', actions)
        self.assertGreater(card.index('class="svc-item-actions"'), card.index("تمدید با پلن"))

    def test_each_risky_action_needs_its_own_permission(self) -> None:
        hold_only = _render(data_limit=None, can_delete=False)
        self.assertIn("غیرفعال‌سازی سرویس", hold_only)
        self.assertNotIn("/services/15/delete", hold_only)
        self.assertNotIn("غیرفعال‌سازی سرویس", _render(data_limit=None, can_hold=False))
        self.assertNotIn("svc-item-ops", _render(data_limit=None, can_delete=False, can_hold=False))


if __name__ == "__main__":
    unittest.main()
