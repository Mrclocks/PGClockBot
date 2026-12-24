"""A failed Telegram or PasarGuard check says what happened, why and what to do; each cause has its own sentence.

Neither the page nor the log carries the bot token or the panel's address.
"""

from __future__ import annotations

import unittest

import httpx

from app.services.bot_link import read_bot_identity, shop_bot_status
from app.services.link_errors import (
    PASARGUARD_ERRORS,
    SHOP_TELEGRAM_ERRORS,
    TELEGRAM_ERRORS,
    LinkFault,
    pasarguard_error_text,
)
from app.services.pasarguard import PasarGuardError

SECRET = "AAHk3vQx9sZr4tW8yLmN2pQ7uV5cB1dE6fG"
TOKEN = f"123456789:{SECRET}"
URL = f"https://api.telegram.org/bot{TOKEN}/getMe"
PANEL = "10.0.0.5:8000"


def dns_failure() -> httpx.ConnectError:
    return httpx.ConnectError("[Errno -2] Name or service not known")


def answers(outcome: httpx.Response | Exception) -> httpx.AsyncClient:
    def handle(request: httpx.Request) -> httpx.Response:
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return httpx.AsyncClient(transport=httpx.MockTransport(handle))


def refusal(code: int, text: str) -> httpx.Response:
    return httpx.Response(code, json={"ok": False, "error_code": code, "description": f"{text} {URL}"})


class TelegramFaultTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_cause_has_its_own_message_and_the_token_is_nowhere(self) -> None:
        cases = {
            LinkFault.TIMEOUT: httpx.ReadTimeout(f"timed out {URL}"),
            LinkFault.ADDRESS: dns_failure(),
            LinkFault.REFUSED: httpx.ConnectError(f"connection refused {URL}"),
            LinkFault.LOGIN: refusal(401, "Unauthorized"),
            LinkFault.SERVER: refusal(502, "Bad Gateway"),
            LinkFault.UNKNOWN: refusal(400, "Bad Request"),
        }
        for fault, outcome in cases.items():
            with self.subTest(fault=fault.value), self.assertLogs("app.services.bot_link", "WARNING") as logs:
                async with answers(outcome) as client:
                    status = await read_bot_identity(client, TOKEN)
                self.assertFalse(status["ok"])
                self.assertEqual(status["error"], TELEGRAM_ERRORS[fault])
                self.assertNotIn(SECRET, "".join(logs.output) + str(status))

    async def test_an_unreadable_token_counts_as_refused(self) -> None:
        async with answers(refusal(404, "Not Found")) as client:
            status = await read_bot_identity(client, "abc")
        self.assertEqual(status["error"], TELEGRAM_ERRORS[LinkFault.LOGIN])

    async def test_a_shop_is_sent_to_the_person_who_runs_the_server(self) -> None:
        async with answers(httpx.ReadTimeout("slow")) as client:
            status = shop_bot_status(await read_bot_identity(client, TOKEN))
        self.assertEqual(status["error"], SHOP_TELEGRAM_ERRORS[LinkFault.TIMEOUT])
        self.assertIn("مدیر پنل", status["error"])


class PasarGuardFaultTests(unittest.TestCase):
    def test_each_cause_has_its_own_message_without_the_address(self) -> None:
        cases = {
            LinkFault.TIMEOUT: httpx.ReadTimeout(f"timed out {PANEL}"),
            LinkFault.ADDRESS: dns_failure(),
            LinkFault.REFUSED: httpx.ConnectError(f"refused {PANEL}"),
            LinkFault.LOGIN: PasarGuardError(f"{PANEL} unauthorized", 401),
            LinkFault.SERVER: PasarGuardError(f"{PANEL} oops", 500),
            LinkFault.UNKNOWN: RuntimeError(f"{PANEL} strange"),
        }
        shown = {fault: pasarguard_error_text(exc) for fault, exc in cases.items()}
        self.assertEqual(shown, {fault: PASARGUARD_ERRORS[fault] for fault in cases})
        self.assertEqual(len(set(shown.values())), len(cases))
        self.assertNotIn(PANEL, "".join(shown.values()))


if __name__ == "__main__":
    unittest.main()
