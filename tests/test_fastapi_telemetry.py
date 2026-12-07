"""The panel app keeps FastAPI's own OpenTelemetry instrumentation off, so no OpenTelemetry release can break a request."""

from __future__ import annotations

import unittest
from unittest.mock import patch

import httpx

from app.api.app import create_api_app
from app.api.fastapi_telemetry import TELEMETRY_OFF, telemetry_options


class _BrokenLoggerProvider:
    """A provider FastAPI takes for a configured one, whose logger API does not match FastAPI's call."""

    def get_logger(self, name: str) -> None:
        raise TypeError("get_logger() takes 1 positional argument")


class PanelTelemetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_request_succeeds_even_when_the_opentelemetry_logger_api_does_not_match(self) -> None:
        try:
            from fastapi.telemetry import _asgi
        except ImportError:
            self.skipTest("this FastAPI release has no built-in telemetry")
        app = create_api_app()
        # FastAPI 0.165.1 reads the provider through ``_asgi._logs``; 0.165.2 imports the function itself.
        provider_owner = getattr(_asgi, "_logs", _asgi)
        with patch.object(provider_owner, "get_logger_provider", return_value=_BrokenLoggerProvider()):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://panel.test") as client:
                response = await client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["ok"], True)

    def test_options_switch_every_signal_off_or_are_empty_on_older_fastapi(self) -> None:
        options = telemetry_options()
        if options:
            self.assertEqual(options["telemetry"], TELEMETRY_OFF)
        with patch("app.api.fastapi_telemetry.inspect.signature") as signature:
            signature.return_value.parameters = {"self": None, "title": None}
            self.assertEqual(telemetry_options(), {})


if __name__ == "__main__":
    unittest.main()
