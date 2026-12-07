"""A panel client logs in once, however many callers need a token at the same time."""

from __future__ import annotations

import asyncio
import base64
import json
import time
import unittest
from collections.abc import Awaitable, Callable

import httpx

from app.services import pg_read_resilience as resilience
from app.services.pasarguard import PasarGuardClient, PasarGuardError

BASE = "https://panel.example"
LOGIN_PATH = "/api/admin/token"
CONCURRENT_CALLERS = 5
# A real login takes a network round trip, during which other callers run.
LOGIN_ROUND_TRIP_SEC = 0.01

Handler = Callable[[httpx.Request], Awaitable[httpx.Response]]


def _jwt(subject: str, exp: float) -> str:
    def part(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{part({'alg': 'HS256'})}.{part({'sub': subject, 'exp': exp})}.signature"


class PanelDouble:
    """Fake PasarGuard: counts logins, issues a new token per login, can be held or fail."""

    def __init__(self, subject: str, *, login_status: int = 200) -> None:
        self.subject = subject
        self.login_status = login_status
        self.logins = 0
        self.release = asyncio.Event()
        self.release.set()
        self.login_started = asyncio.Event()
        self.valid_tokens: set[str] = set()
        self.raise_on_login: Exception | None = None

    def issue(self) -> str:
        token = _jwt(self.subject, time.time() + 86400 + len(self.valid_tokens))
        self.valid_tokens.add(token)
        return token

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == LOGIN_PATH:
            self.logins += 1
            self.login_started.set()
            await self.release.wait()
            await asyncio.sleep(LOGIN_ROUND_TRIP_SEC)
            if self.raise_on_login is not None:
                raise self.raise_on_login
            if self.login_status != 200:
                return httpx.Response(self.login_status, json={"detail": "bad credentials"})
            return httpx.Response(200, json={"access_token": self.issue()})
        bearer = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if bearer not in self.valid_tokens:
            return httpx.Response(401, json={"detail": "expired"})
        return httpx.Response(200, json={"ok": True})


class SingleLoginTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        resilience.reset_read_circuits()

    async def _client(self, panel: PanelDouble, *, username: str = "shop") -> PasarGuardClient:
        client = PasarGuardClient(username=username, password="secret")
        client.base_url = BASE
        client._api_base_resolved = True
        client._validated_base, client._validated_until = BASE, float("inf")
        await client.close()
        client._client = httpx.AsyncClient(base_url=BASE, transport=httpx.MockTransport(panel.handle))
        self.addAsyncCleanup(client.close)
        return client

    async def _ensure_many(self, client: PasarGuardClient) -> list[str | BaseException]:
        return await asyncio.gather(
            *(client.ensure_token() for _ in range(CONCURRENT_CALLERS)), return_exceptions=True
        )

    async def test_concurrent_callers_share_one_login(self) -> None:
        panel = PanelDouble("shop")
        client = await self._client(panel)
        tokens = await self._ensure_many(client)
        self.assertEqual(panel.logins, 1)
        self.assertEqual(len(set(tokens)), 1)
        self.assertIn(tokens[0], panel.valid_tokens)

    async def test_a_later_caller_reuses_the_token_without_logging_in(self) -> None:
        panel = PanelDouble("shop")
        client = await self._client(panel)
        first = await client.ensure_token()
        self.assertEqual(await client.ensure_token(), first)
        self.assertEqual(panel.logins, 1)

    async def test_a_rejected_login_is_tried_once_and_every_waiter_sees_the_error(self) -> None:
        panel = PanelDouble("shop", login_status=401)
        client = await self._client(panel)
        outcomes = await self._ensure_many(client)
        self.assertEqual(panel.logins, 1)
        self.assertTrue(all(isinstance(outcome, PasarGuardError) for outcome in outcomes))
        self.assertIsNone(client._token)

    async def test_a_timed_out_login_is_tried_once_and_the_next_call_tries_again(self) -> None:
        panel = PanelDouble("shop")
        panel.raise_on_login = httpx.ReadTimeout("panel too slow")
        client = await self._client(panel)
        outcomes = await self._ensure_many(client)
        self.assertEqual(panel.logins, 1)
        self.assertTrue(all(isinstance(outcome, httpx.TimeoutException) for outcome in outcomes))

        panel.raise_on_login = None
        self.assertIn(await client.ensure_token(), panel.valid_tokens)
        self.assertEqual(panel.logins, 2)

    async def test_a_cancelled_caller_does_not_cancel_the_shared_login(self) -> None:
        panel = PanelDouble("shop")
        panel.release.clear()
        client = await self._client(panel)
        impatient = asyncio.create_task(client.ensure_token())
        patient = asyncio.create_task(client.ensure_token())
        await panel.login_started.wait()
        impatient.cancel()
        panel.release.set()
        self.assertIn(await patient, panel.valid_tokens)
        with self.assertRaises(asyncio.CancelledError):
            await impatient
        self.assertEqual(panel.logins, 1)

    async def test_concurrent_401s_for_one_expired_token_share_one_relogin(self) -> None:
        panel = PanelDouble("shop")
        client = await self._client(panel)
        client._token = _jwt("shop", time.time() + 86400 - 1)  # unknown to the panel: answers 401
        results = await asyncio.gather(
            *(client.request("GET", f"/api/user/u{index}", use_cache=False) for index in range(CONCURRENT_CALLERS))
        )
        self.assertEqual(results, [{"ok": True}] * CONCURRENT_CALLERS)
        self.assertEqual(panel.logins, 1)

    async def test_a_late_401_does_not_discard_a_newer_token(self) -> None:
        panel = PanelDouble("shop")
        client = await self._client(panel)
        newer = await client.ensure_token()
        client.discard_rejected_token(_jwt("shop", time.time() + 10))
        self.assertEqual(client._token, newer)
        client.discard_rejected_token(newer)
        self.assertIsNone(client._token)

    async def test_owner_and_shop_clients_log_in_separately_and_never_wait_for_each_other(self) -> None:
        owner_panel = PanelDouble("owner")
        owner_panel.release.clear()
        shop_panel = PanelDouble("shop")
        owner = await self._client(owner_panel, username="owner")
        shop = await self._client(shop_panel, username="shop")

        owner_login = asyncio.create_task(owner.ensure_token())
        await owner_panel.login_started.wait()
        shop_token = await asyncio.wait_for(shop.ensure_token(), timeout=2)
        self.assertFalse(owner_login.done())

        owner_panel.release.set()
        owner_token = await owner_login
        self.assertIn(shop_token, shop_panel.valid_tokens)
        self.assertIn(owner_token, owner_panel.valid_tokens)
        self.assertNotEqual(owner_token, shop_token)
        self.assertEqual((owner_panel.logins, shop_panel.logins), (1, 1))


if __name__ == "__main__":
    unittest.main()
