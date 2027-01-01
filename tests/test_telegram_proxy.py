"""A service's Telegram proxy: shown only when the panel lists one, only to its owner, and never a foreign link."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx

from app.bot.handlers import service_telegram_proxy as screen
from app.bot.handlers import services
from app.services import telegram_proxy
from app.services.pasarguard import PasarGuardClient, PasarGuardError
from app.services.telegram_proxy import MAX_PROXIES, service_telegram_proxies, telegram_proxy_links

SECRET = "ee" + "ab" * 16 + "www.example.org".encode().hex()
PROXY = f"tg://proxy?server=mtp.example.net&port=8443&secret={SECRET}"
SHARED = f"https://t.me/proxy?server=mtp.example.net&port=8443&secret={SECRET}"
SUB_URL = "https://sub.example/sub/TOKEN1234567"


def page(*links: Any) -> dict[str, Any]:
    return {"body": {"links": ["vless://x@1.2.3.4:443#a", *links]}, "headers": {}}


def panel(**answer: Any) -> MagicMock:
    return MagicMock(subscription_page=AsyncMock(**answer))


class ProxyLinkTests(unittest.TestCase):
    def test_only_the_proxies_are_taken_once_and_in_order(self) -> None:
        other = PROXY.replace("8443", "443")
        self.assertEqual(telegram_proxy_links(page(PROXY, other, PROXY)), (SHARED, SHARED.replace("8443", "443")))

    def test_an_ipv6_server_survives(self) -> None:
        (link,) = telegram_proxy_links(page(PROXY.replace("mtp.example.net", "2001:db8::1")))
        self.assertEqual(parse_qs(urlsplit(link).query)["server"], ["2001:db8::1"])

    def test_malformed_and_foreign_links_are_dropped(self) -> None:
        for bad in (
            None, 5, "", "tg://proxy?", "tg://resolve?domain=x", "https://evil.example/proxy?server=a&port=1&secret=" + SECRET,
            PROXY.replace("8443", "0"), PROXY.replace("8443", "70000"), PROXY.replace("8443", "٤٤٣"),
            PROXY.replace("mtp.example.net", "a%20b"), PROXY.replace(SECRET, "short"), PROXY.replace(SECRET, "<b>" * 10),
            "tg://webproxy?server=a.example&secret=" + SECRET,
        ):
            with self.subTest(bad=bad):
                self.assertEqual(telegram_proxy_links(page(bad)), ())

    def test_an_unexpected_answer_offers_nothing(self) -> None:
        for answer in (None, [], {}, {"body": None}, {"body": {"links": "x"}}, {"raw": "html"}):
            self.assertEqual(telegram_proxy_links(answer), ())

    def test_a_long_list_is_cut(self) -> None:
        many = [PROXY.replace("8443", str(8000 + number)) for number in range(30)]
        self.assertEqual(len(telegram_proxy_links(page(*many))), MAX_PROXIES)


class PanelReadTests(unittest.IsolatedAsyncioTestCase):
    async def _read(self, client: MagicMock, url: str | None = SUB_URL) -> tuple[str, ...]:
        with patch.object(telegram_proxy, "get_pg", return_value=client):
            return await service_telegram_proxies(url)

    async def test_the_services_own_token_is_read(self) -> None:
        client = panel(return_value=page(PROXY))
        self.assertEqual(await self._read(client), (SHARED,))
        client.subscription_page.assert_awaited_once_with("TOKEN1234567", subscription_url=SUB_URL)

    async def test_a_failing_panel_offers_nothing_and_the_token_is_not_logged(self) -> None:
        for error in (PasarGuardError("no TOKEN1234567", 404), httpx.ReadTimeout("TOKEN1234567"), TimeoutError(), ValueError("TOKEN1234567")):
            with self.assertLogs(telegram_proxy.logger) as logs:
                self.assertEqual(await self._read(panel(side_effect=error)), ())
            self.assertNotIn("TOKEN1234567", "".join(logs.output))

    async def test_a_public_domain_with_its_own_path_is_read_from_the_panels_path(self) -> None:
        asked: list[str] = []

        async def answer(_client: PasarGuardClient, _method: str, url: str, **_kwargs: Any) -> dict[str, Any]:
            asked.append(urlsplit(url).path)
            if asked[-1].startswith("/shop/"):
                raise PasarGuardError("not here", 404)
            return page(PROXY)

        client = PasarGuardClient()
        client.base_url, client.settings = "https://panel.example", SimpleNamespace(pg_subscription_path="/sub")
        with patch.object(PasarGuardClient, "request", answer):
            self.assertEqual(await self._read(client, "https://sub.example/shop/sub/TOKEN1234567"), (SHARED,))
        self.assertEqual(asked, ["/shop/sub/TOKEN1234567/raw", "/sub/TOKEN1234567/raw"])

    async def test_a_service_without_a_link_asks_nothing(self) -> None:
        client = panel(return_value=page(PROXY))
        self.assertEqual(await self._read(client, None), ())
        client.subscription_page.assert_not_awaited()


class ProxyScreenTests(unittest.IsolatedAsyncioTestCase):
    async def _open(self, links: tuple[str, ...], *, is_owner: bool = True) -> tuple[MagicMock, AsyncMock, AsyncMock]:
        callback = MagicMock(data="svc:tgp:7", answer=AsyncMock(), message=MagicMock())
        service = SimpleNamespace(id=7, subscription_url=SUB_URL)
        with (
            patch.object(screen, "customer_may_use_service", AsyncMock(return_value=is_owner)),
            patch.object(screen, "refresh_saved_link", AsyncMock()),
            patch.object(screen, "get_all_settings", AsyncMock(return_value={})),
            patch.object(screen, "service_telegram_proxies", AsyncMock(return_value=links)) as read,
            patch.object(screen, "safe_edit_text", AsyncMock()) as shown,
        ):
            await screen.show_telegram_proxies(callback, MagicMock(get=AsyncMock(return_value=service)), SimpleNamespace(id=1))
        return callback, read, shown

    async def test_each_proxy_is_a_button_and_back_leads_to_more(self) -> None:
        _callback, _read, shown = await self._open((SHARED, SHARED + "1"))
        buttons = [button for row in shown.await_args.kwargs["reply_markup"].inline_keyboard for button in row]
        self.assertEqual([button.url for button in buttons], [SHARED, SHARED + "1", None])
        self.assertEqual(buttons[-1].callback_data, "svc:more:7")
        self.assertNotIn(SECRET, shown.await_args.args[1])

    async def test_another_customers_service_is_refused_before_the_panel_is_asked(self) -> None:
        callback, read, shown = await self._open((SHARED,), is_owner=False)
        read.assert_not_awaited()
        shown.assert_not_awaited()
        self.assertTrue(callback.answer.await_args.kwargs["show_alert"])

    async def test_a_proxy_that_is_gone_is_an_alert(self) -> None:
        callback, _read, shown = await self._open(())
        shown.assert_not_awaited()
        self.assertEqual(callback.answer.await_args.args[0], screen.NO_PROXY)

    async def test_more_shows_the_button_only_when_the_panel_lists_a_proxy(self) -> None:
        service = SimpleNamespace(id=7, pg_username="me", pg_user_id=None, subscription_url=SUB_URL)
        for links, is_shown in (((SHARED,), True), ((), False)):
            callback = MagicMock(data="svc:more:7", answer=AsyncMock(), message=MagicMock())
            with (
                self.subTest(links=links),
                patch.object(services, "customer_may_use_service", AsyncMock(return_value=True)),
                patch.object(services, "get_all_settings", AsyncMock(return_value={})),
                patch.object(services, "is_external_service", return_value=False),
                patch.object(services, "service_has_wireguard", AsyncMock(return_value=False)),
                patch.object(services, "service_telegram_proxies", AsyncMock(return_value=links)),
                patch.object(services, "safe_edit_text", AsyncMock()) as shown,
            ):
                await services.svc_more(callback, MagicMock(get=AsyncMock(return_value=service)), SimpleNamespace(id=1))
            rows = shown.await_args.kwargs["reply_markup"].inline_keyboard
            self.assertEqual("svc:tgp:7" in [button.callback_data for row in rows for button in row], is_shown)


if __name__ == "__main__":
    unittest.main()
