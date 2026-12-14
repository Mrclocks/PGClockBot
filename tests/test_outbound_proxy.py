"""Outbound proxy routes: Telegram, the panel and payment gateways each follow only their own setting."""

from __future__ import annotations

import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from aiogram.exceptions import TelegramNetworkError

from app.services import outbound_proxy
from app.services.outbound_proxy import (
    ProxyRoute,
    ProxyUrlError,
    parse_proxy_url,
    route_http_client,
    route_status,
    startup_summary,
    telegram_session,
)
from app.services.pasarguard import new_panel_http_client

PROXY_PASSWORD = "s3cr3t-Proxy-Pass"


def settings_with(**routes: str) -> SimpleNamespace:
    values = {"telegram_proxy_url": "", "panel_proxy_url": "", "payment_proxy_url": ""}
    values.update(routes)
    return SimpleNamespace(**values)


class FakeHttpProxy:
    """A local HTTP proxy that records request lines and answers every request itself."""

    def __init__(self) -> None:
        self.request_lines: list[str] = []
        self.server: asyncio.AbstractServer | None = None

    @property
    def url(self) -> str:
        assert self.server is not None
        return f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"

    async def __aenter__(self) -> FakeHttpProxy:
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self.server is not None
        self.server.close()
        await self.server.wait_closed()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        self.request_lines.append(head.split(b"\r\n", 1)[0].decode())
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
        await writer.drain()
        writer.close()


class FakeSocksProxy:
    """A local SOCKS5 proxy that records the destination exactly as the client sent it."""

    def __init__(self) -> None:
        self.destinations: list[tuple[str, str, int]] = []
        self.server: asyncio.AbstractServer | None = None

    @property
    def port(self) -> int:
        assert self.server is not None
        return self.server.sockets[0].getsockname()[1]

    async def __aenter__(self) -> FakeSocksProxy:
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self.server is not None
        self.server.close()
        await self.server.wait_closed()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        _version, method_count = await reader.readexactly(2)
        await reader.readexactly(method_count)
        writer.write(b"\x05\x00")
        _version, _command, _reserved, address_type = await reader.readexactly(4)
        if address_type == 3:
            length = (await reader.readexactly(1))[0]
            host, kind = (await reader.readexactly(length)).decode(), "domain"
        else:
            size = 4 if address_type == 1 else 16
            host, kind = (await reader.readexactly(size)).hex(), "ip"
        port = int.from_bytes(await reader.readexactly(2), "big")
        self.destinations.append((kind, host, port))
        writer.write(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
        await writer.drain()
        if port == 443:
            writer.close()
            return
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
        await writer.drain()
        writer.close()


class ProxyAddressParsingTests(unittest.TestCase):
    def test_socks5_is_always_resolved_by_the_proxy(self) -> None:
        target = parse_proxy_url("socks5://127.0.0.1:10808")
        assert target is not None
        self.assertEqual(target.httpx_url, "socks5h://127.0.0.1:10808")
        self.assertEqual(target.env_value, "socks5h://127.0.0.1:10808")

    def test_credentials_are_kept_for_the_connection_but_hidden_from_display(self) -> None:
        target = parse_proxy_url(f"socks5h://user:{PROXY_PASSWORD}@proxy.example.com:1080")
        assert target is not None
        self.assertIn(PROXY_PASSWORD, target.httpx_url)
        self.assertNotIn(PROXY_PASSWORD, target.display)
        self.assertEqual(target.display, "socks5://***@proxy.example.com:1080")

    def test_ipv6_proxy_host_is_bracketed(self) -> None:
        target = parse_proxy_url("http://[::1]:8080")
        assert target is not None
        self.assertEqual(target.httpx_url, "http://[::1]:8080")

    def test_empty_address_means_direct(self) -> None:
        self.assertIsNone(parse_proxy_url("  "))

    def test_unusable_addresses_are_rejected(self) -> None:
        for raw in (
            "https://proxy.example.com:443",
            "socks4://proxy.example.com:1080",
            "vless://uuid@proxy.example.com:443",
            "proxy.example.com:1080",
            "socks5://proxy.example.com",
            "socks5://proxy.example.com:0",
            "socks5://proxy.example.com:70000",
            "socks5://proxy.example.com:1080/path",
            "socks5://proxy.example.com:1080?x=1",
            "socks5://proxy.example.com:1080\nX: y",
            "socks5://<script>:1080",
            "socks5://a b:1080",
            "socks5://" + "a" * 600 + ":1080",
        ):
            with self.subTest(raw=raw), self.assertRaises(ProxyUrlError):
                parse_proxy_url(raw)


class RouteStatusTests(unittest.TestCase):
    def test_each_route_reports_its_own_mode_without_credentials(self) -> None:
        settings = settings_with(
            telegram_proxy_url=f"socks5://u:{PROXY_PASSWORD}@127.0.0.1:1080",
            payment_proxy_url="ftp://broken",
        )
        with patch.object(outbound_proxy, "get_settings", return_value=settings):
            statuses = {status.route: status for status in outbound_proxy.all_route_statuses()}
            summary = startup_summary()
        self.assertEqual(statuses[ProxyRoute.TELEGRAM].mode, "proxy")
        self.assertEqual(statuses[ProxyRoute.PANEL].mode, "direct")
        self.assertEqual(statuses[ProxyRoute.PAYMENT].mode, "invalid")
        self.assertNotIn(PROXY_PASSWORD, summary)
        self.assertNotIn(PROXY_PASSWORD, statuses[ProxyRoute.TELEGRAM].proxy_display)
        self.assertIn("payment=invalid (direct)", summary)

    def test_an_invalid_address_connects_directly(self) -> None:
        with patch.object(outbound_proxy, "get_settings", return_value=settings_with(panel_proxy_url="nonsense")):
            self.assertIsNone(outbound_proxy.configured_proxy(ProxyRoute.PANEL))


class SocksNotInstalledTests(unittest.TestCase):
    def test_a_socks_route_connects_directly_until_its_packages_are_installed(self) -> None:
        settings = settings_with(telegram_proxy_url="socks5://127.0.0.1:1080", panel_proxy_url="http://127.0.0.1:3128")
        with patch.object(outbound_proxy, "get_settings", return_value=settings), \
                patch.object(outbound_proxy, "socks_support_installed", return_value=False):
            self.assertIsNone(outbound_proxy.configured_proxy(ProxyRoute.TELEGRAM))
            self.assertIsNotNone(outbound_proxy.configured_proxy(ProxyRoute.PANEL))
            status = route_status(ProxyRoute.TELEGRAM)
            session = telegram_session()
        self.assertEqual(status.mode, "invalid")
        self.assertEqual(status.invalid_reason, outbound_proxy.SOCKS_NOT_INSTALLED)
        self.assertIsNone(session.proxy)


class RouteTrafficTests(unittest.IsolatedAsyncioTestCase):
    async def test_payment_route_uses_only_its_own_proxy(self) -> None:
        async with FakeHttpProxy() as payment_proxy:
            settings = settings_with(payment_proxy_url=payment_proxy.url)
            with patch.object(outbound_proxy, "get_settings", return_value=settings):
                async with route_http_client(ProxyRoute.PAYMENT) as client:
                    response = await client.get("http://gateway.invalid/verify")
        self.assertEqual(response.text, "ok")
        self.assertEqual(payment_proxy.request_lines, ["GET http://gateway.invalid/verify HTTP/1.1"])

    async def test_a_direct_route_ignores_proxy_variables_in_the_environment(self) -> None:
        async with FakeHttpProxy() as stray_proxy, FakeHttpProxy() as destination:
            env = {"HTTP_PROXY": stray_proxy.url, "HTTPS_PROXY": stray_proxy.url, "ALL_PROXY": stray_proxy.url}
            with patch.dict(os.environ, env), patch.object(outbound_proxy, "get_settings", return_value=settings_with()):
                async with route_http_client(ProxyRoute.PAYMENT) as client:
                    await client.get(destination.url + "/verify")
        self.assertEqual(stray_proxy.request_lines, [])
        self.assertEqual(destination.request_lines, ["GET /verify HTTP/1.1"])

    async def test_panel_client_follows_the_panel_route(self) -> None:
        async with FakeHttpProxy() as panel_proxy:
            settings = settings_with(panel_proxy_url=panel_proxy.url, payment_proxy_url="socks5://127.0.0.1:9")
            with patch.object(outbound_proxy, "get_settings", return_value=settings):
                async with new_panel_http_client("http://panel.invalid") as client:
                    await client.get("/api/system")
        self.assertEqual(panel_proxy.request_lines, ["GET http://panel.invalid/api/system HTTP/1.1"])

    async def test_socks5_sends_the_hostname_to_the_proxy_instead_of_resolving_it(self) -> None:
        async with FakeSocksProxy() as socks:
            settings = settings_with(payment_proxy_url=f"socks5://127.0.0.1:{socks.port}")
            with patch.object(outbound_proxy, "get_settings", return_value=settings):
                async with route_http_client(ProxyRoute.PAYMENT) as client:
                    response = await client.get("http://gateway.invalid/verify")
        self.assertEqual(response.text, "ok")
        self.assertEqual(socks.destinations, [("domain", "gateway.invalid", 80)])

    async def test_telegram_bots_reach_telegram_through_the_telegram_proxy(self) -> None:
        async with FakeSocksProxy() as socks:
            settings = settings_with(telegram_proxy_url=f"socks5://127.0.0.1:{socks.port}")
            with patch.object(outbound_proxy, "get_settings", return_value=settings):
                from aiogram import Bot

                bot = Bot(token="123456:" + "A" * 35, session=telegram_session())
                try:
                    with self.assertRaises(TelegramNetworkError):
                        await bot.get_me(request_timeout=5)
                finally:
                    await bot.session.close()
                status = route_status(ProxyRoute.TELEGRAM)
        self.assertEqual(socks.destinations, [("domain", "api.telegram.org", 443)])
        self.assertTrue(status.is_failing)
        self.assertEqual(status.last_error_kind, "TelegramNetworkError")

    async def test_unreachable_proxy_fails_as_a_transport_error_and_is_recorded(self) -> None:
        # Payment providers already treat transport errors as an unknown outcome, never as a refusal.
        settings = settings_with(payment_proxy_url=f"http://u:{PROXY_PASSWORD}@127.0.0.1:9")
        with patch.object(outbound_proxy, "get_settings", return_value=settings):
            async with route_http_client(ProxyRoute.PAYMENT) as client:
                with self.assertRaises(httpx.TransportError):
                    await client.get("http://gateway.invalid/verify")
            status = route_status(ProxyRoute.PAYMENT)
        self.assertTrue(status.is_failing)
        self.assertNotIn(PROXY_PASSWORD, status.last_error_kind)


class DoctorTelegramCheckTests(unittest.IsolatedAsyncioTestCase):
    async def test_doctor_reaches_telegram_through_the_telegram_proxy(self) -> None:
        from app.cli.doctor_cmds import _telegram_check

        token = "123456:" + "C" * 35
        async with FakeSocksProxy() as socks:
            settings = settings_with(telegram_proxy_url=f"socks5://127.0.0.1:{socks.port}")
            with patch.object(outbound_proxy, "get_settings", return_value=settings):
                name, status, detail, _fix = await asyncio.to_thread(_telegram_check, token)
        self.assertEqual(socks.destinations, [("domain", "api.telegram.org", 443)])
        self.assertEqual((name, status), ("bot_getMe", "FAIL"))
        self.assertNotIn("C" * 35, detail)


class BotFactoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_shop_and_notification_bots_get_the_telegram_proxy(self) -> None:
        from app.services.notify_bot import open_bot

        settings = settings_with(telegram_proxy_url="socks5://127.0.0.1:10808")
        with patch.object(outbound_proxy, "get_settings", return_value=settings):
            bot = open_bot("123456:" + "B" * 35)
        try:
            self.assertEqual(bot.session.proxy, "socks5://127.0.0.1:10808")
        finally:
            await bot.session.close()


if __name__ == "__main__":
    unittest.main()
