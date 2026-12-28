"""PasarGuard pages during an outage say so: never «nothing here», a zero, or the raw error."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.services.pasarguard import PasarGuardError
from app.services.pg_overview import ADMIN_READS_AT_ONCE, read_admin_usage
from app.services.pg_overview_view import overview_view
from tests.test_overview_redesign import _render
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

SECRET = "https://panel.internal:8000/api token=abc123"
EMPTY_TEXTS = ("هنوز کاربری نیست", "هنوز قالبی", "گروهی یافت نشد", "هنوز هاستی", "نودی یافت نشد", "ادمینی یافت نشد")


class BrokenPanel:
    """Every read fails the way an unreachable panel does."""

    def __getattr__(self, name: str) -> AsyncMock:
        return AsyncMock(side_effect=PasarGuardError(SECRET))


class PanelOutagePageTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.enterContext(patch("app.api.app.is_pg_panel_blocked", return_value=False))
        self.enterContext(patch("app.services.authz.can_pg_page", return_value=True))
        actions = dict.fromkeys(("read", "create", "update", "delete", "reset_usage", "revoke_sub", "disable", "enable"), True)
        self.enterContext(patch("app.api.pg_user_pages.staff_user_actions", return_value=actions))

    async def test_lists_say_the_panel_did_not_answer_and_offer_a_retry(self) -> None:
        panel = AsyncMock(return_value=BrokenPanel())
        with patch("app.services.pg_read.staff_pg_read_client", panel):
            for name in ("users", "templates", "groups", "hosts", "nodes", "admins"):
                with self.subTest(page=name):
                    page = await self.call(OWNER_SESSION, "GET", f"/pg/{name}")
                    self.assertEqual(page.status_code, 200)
                    self.assertIn("تلاش دوباره", page.text)
                    self.assertIn(f'href="/pg/{name}', page.text)
                    self.assertNotIn("abc123", page.text)
                    for text in EMPTY_TEXTS:
                        self.assertNotIn(text, page.text)

    def test_the_overview_shows_dashes_not_zeros(self) -> None:
        unknown = dict.fromkeys(("admins", "groups", "hosts", "nodes", "users"))
        view = overview_view(owner=True, system_stats=None, user_stats=None, nodes=None)
        page = _render(
            "_pg_dash_body.html", staff={"pg_is_owner": True}, view=view, host_gauges=None, counts=unknown,
            flash_err="x", pg_perms=["pg_users", "pg_nodes"], nodes=[], nodes_overview=None,
        )
        self.assertIn("<span>— ادمین</span>", page)
        self.assertIn("<span>— نود</span>", page)
        users = page.split('aria-label="کاربران پاسارگارد"', 1)[1].split("</section>", 1)[0]
        self.assertEqual(users.count("—"), 6, "the total and its five states")
        self.assertNotIn("۰", users)


class OverviewCountTests(RoutesHarness):
    def test_counts_are_known_only_when_the_panel_answered(self) -> None:
        for stats, known in ((None, False), ({}, True), ({"total_user": 0}, True)):
            view = overview_view(owner=True, system_stats=stats, user_stats=None, nodes=None)
            self.assertIs(view["counts_known"], known)


class AdminUsageTests(RoutesHarness):
    async def test_missing_figures_are_read_together_and_one_failure_spoils_nothing(self) -> None:
        running = highest = 0

        async def get_admin(name: str) -> dict:
            nonlocal running, highest
            running += 1
            highest = max(highest, running)
            await asyncio.sleep(0.01)
            running -= 1
            if name == "a3":
                raise PasarGuardError("down")
            return {"username": name, "total_users": 7}

        admins = [{"username": f"A{n}"} for n in range(12)] + [{"username": "known", "total_users": 2}, {"username": ""}]
        usage = await read_admin_usage(SimpleNamespace(get_admin=get_admin), admins, {})
        self.assertEqual(len(usage), 13)
        self.assertEqual(highest, ADMIN_READS_AT_ONCE)
        self.assertEqual(usage["a1"]["users_used"], 7)
        self.assertEqual(usage["known"]["users_used"], 2)
        self.assertIsNone(usage["a3"]["users_used"])
