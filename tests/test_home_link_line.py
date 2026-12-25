"""The link to PasarGuard on the home page is one line with its cause; the figures are on «سلامت سیستم»."""

from __future__ import annotations

import re
import unittest

from app.api.app import templates
from app.services import pg_link_health
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness


def line(circuit: dict | None = None) -> str:
    source = '{% from "_pg_link_state.html" import link_health_line %}{{ link_health_line(health, "/tools/health") }}'
    return templates.env.from_string(source).render(health=pg_link_health.snapshot(circuit))


class LinkLineTests(unittest.TestCase):
    def setUp(self) -> None:
        pg_link_health.reset()
        self.addCleanup(pg_link_health.reset)

    def test_a_healthy_link_is_its_name_and_nothing_more(self) -> None:
        pg_link_health.record_success(0.05)
        html = line()
        self.assertIn("ارتباط با پاسارگارد", html)
        self.assertNotIn('class="badge', html)
        self.assertNotIn("<small", html)
        self.assertNotIn(" ms", html)

    def test_the_cause_of_a_failing_link_is_always_shown(self) -> None:
        pg_link_health.record_success(0.05)
        pg_link_health.record_failure("dns")
        cause = pg_link_health.KIND_LABELS["dns"]
        self.assertRegex(line(), rf'<small class="muted">{re.escape(cause)}</small>.*badge warn')
        self.assertRegex(line({"paused": True, "retry_in_sec": 5}), rf"{re.escape(cause)}.*badge error")


class LinkFiguresPageTests(RoutesHarness):
    async def test_the_figures_are_on_system_health(self) -> None:
        page = await self.call(OWNER_SESSION, "GET", "/tools/health")
        self.assertEqual(page.status_code, 200)
        self.assertIn("خطاهای یک ساعت اخیر", page.text)
