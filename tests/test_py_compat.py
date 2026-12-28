"""The Python 3.10 stand-ins behave like the 3.11 standard library they replace."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import io
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app.py_compat import TIMEOUT_ERRORS, StrEnum, file_digest, gather_or_cancel, timeout
from app.services import reseller_subscription_overview as overview
from app.services.bot_migration import transfer

ROOT = Path(__file__).resolve().parents[1]


class Colour(StrEnum):
    RED = "red"
    DARK_BLUE = "dark_blue"


class StrEnumTests(unittest.TestCase):
    def test_members_are_their_string_value(self) -> None:
        self.assertEqual(Colour.RED, "red")
        self.assertEqual(str(Colour.RED), "red")
        self.assertEqual(f"{Colour.DARK_BLUE}", "dark_blue")
        self.assertIs(Colour("red"), Colour.RED)

    def test_service_list_states_load_and_read_as_their_value(self) -> None:
        # «سرویس‌های من» states are a StrEnum; on Python 3.10 they must come from the stand-in.
        from app.services.service_list_status import ServiceListState

        self.assertEqual(ServiceListState.VOLUME_FINISHED, "limited")
        self.assertEqual(f"{ServiceListState.EXPIRED}", "expired")
        self.assertIs(ServiceListState("on_hold"), ServiceListState.ON_HOLD)

    def test_error_page_audience_loads_and_reads_as_its_value(self) -> None:
        from app.api.error_pages import ErrorAudience

        self.assertEqual(ErrorAudience.CUSTOMER, "customer")
        self.assertEqual(f"{ErrorAudience.PANEL}", "panel")

    def test_device_limit_policy_loads_and_reads_as_its_value(self) -> None:
        from app.services.device_limit import HwidPolicy

        self.assertEqual(HwidPolicy.UNLIMITED, "unlimited")
        self.assertEqual(f"{HwidPolicy.LIMIT}", "limit")
        self.assertIs(HwidPolicy("panel"), HwidPolicy.PANEL)

    def test_outbound_proxy_route_loads_and_reads_as_its_value(self) -> None:
        from app.services.outbound_proxy import ProxyRoute

        self.assertEqual(ProxyRoute.TELEGRAM, "telegram")
        self.assertEqual(f"{ProxyRoute.PAYMENT}", "payment")
        self.assertIs(ProxyRoute("panel"), ProxyRoute.PANEL)

    def test_connection_fault_loads_and_reads_as_its_value(self) -> None:
        from app.services.link_errors import LinkFault

        self.assertEqual(LinkFault.TIMEOUT, "timeout")
        self.assertEqual(f"{LinkFault.LOGIN}", "login")
        self.assertIs(LinkFault("address"), LinkFault.ADDRESS)


class NewerNamesTests(unittest.TestCase):
    def test_no_module_uses_a_name_python_310_does_not_have(self) -> None:
        # Servers on 3.10 stop at the first such import, and it hides the next one.
        newer = {"enum": {"StrEnum"}, "datetime": {"UTC"}, "asyncio": {"timeout", "TaskGroup"},
                 "hashlib": {"file_digest"}, "typing": {"Self", "Never", "assert_never", "LiteralString"}}
        found = []
        for path in sorted((ROOT / "app").rglob("*.py")):
            if path.name == "py_compat.py":
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ImportFrom) and node.module in newer:
                    found += [f"{path.name}: {a.name}" for a in node.names if a.name in newer[node.module]]
                elif (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                        and node.attr in newer.get(node.value.id, ())):
                    # ``asyncio.timeout(…)`` imports fine there and fails only when the line runs.
                    found.append(f"{path.name}: {node.value.id}.{node.attr}")
        self.assertEqual(found, [])


class TimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_slow_block_raises_the_builtin_timeout_error(self) -> None:
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            async with timeout(0.05):
                await asyncio.sleep(5)
        self.assertLess(time.monotonic() - started, 1)

    async def test_a_fast_block_is_left_alone(self) -> None:
        async with timeout(1):
            await asyncio.sleep(0)
        await asyncio.sleep(0.02)  # a cancelled timer must not fire later

    async def test_no_delay_means_no_limit(self) -> None:
        async with timeout(None):
            await asyncio.sleep(0.01)

    async def test_other_errors_pass_through(self) -> None:
        with self.assertRaises(ValueError):
            async with timeout(1):
                raise ValueError("boom")


class GatherOrCancelTests(unittest.IsolatedAsyncioTestCase):
    async def test_results_keep_their_order(self) -> None:
        async def value(n: int, delay: float) -> int:
            await asyncio.sleep(delay)
            return n

        self.assertEqual(await gather_or_cancel([value(1, 0.02), value(2, 0)]), [1, 2])

    async def test_a_failure_cancels_the_others_and_is_raised(self) -> None:
        cancelled = asyncio.Event()

        async def slow() -> None:
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        async def broken() -> None:
            await asyncio.sleep(0)
            raise RuntimeError("probe failed")

        with self.assertRaises(RuntimeError):
            await gather_or_cancel([slow(), broken()])
        self.assertTrue(cancelled.is_set())


class FileDigestTests(unittest.TestCase):
    def test_matches_hashlib(self) -> None:
        data = b"x" * 200_000
        self.assertEqual(file_digest(io.BytesIO(data), "sha256").hexdigest(), hashlib.sha256(data).hexdigest())

    def test_a_moved_bots_file_is_checked_by_its_digest(self) -> None:
        with tempfile.NamedTemporaryFile() as sealed:
            sealed.write(b"sealed export")
            sealed.flush()
            self.assertEqual(transfer._file_digest(Path(sealed.name)), hashlib.sha256(b"sealed export").hexdigest())


class WaitTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_wait_that_ran_out_is_caught(self) -> None:
        with self.assertRaises(TIMEOUT_ERRORS):
            await asyncio.wait_for(asyncio.sleep(5), 0.01)

    async def test_a_slow_panel_leaves_the_usage_empty_instead_of_failing_the_page(self) -> None:
        with (patch.object(overview, "USAGE_READ_TIMEOUT_SEC", 0.01),
              patch.object(overview, "read_admin_usage", lambda _name: asyncio.sleep(5))):
            self.assertIsNone(await overview._live_usage("shop"))


if __name__ == "__main__":
    unittest.main()
