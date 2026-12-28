"""Test-run wiring for PostgreSQL: the app URL and per-test database cleanup."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator

import pytest

from tests import network_guard

# No test may reach another machine (AGENTS.md §10); see tests/network_guard.py.
network_guard.install()


def _silence_opentelemetry_logs() -> None:
    """Give OpenTelemetry a no-op logger provider, so FastAPI apps built in tests log nothing to it.

    Many tests build a bare ``FastAPI()``. FastAPI 0.165.1 mistakes OpenTelemetry 1.46's default
    logger provider for a configured one and then calls its logger API with an older signature,
    failing every request. The panel app turns this off itself (``app.api.fastapi_telemetry``).
    """
    try:
        from opentelemetry import logs as otel_logs
    except ImportError:  # OpenTelemetry before 1.46 has only the private module.
        try:
            from opentelemetry import _logs as otel_logs
        except ImportError:  # FastAPI releases without telemetry do not install OpenTelemetry.
            return
    otel_logs.set_logger_provider(otel_logs.NoOpLoggerProvider())


_silence_opentelemetry_logs()


def _load_aiogram_like_the_service() -> None:
    """Run the suite with Telegram types built on demand, as ``run.py`` starts the service."""
    try:
        from app.aiogram_loading import load_aiogram
    except ModuleNotFoundError:
        return  # lightweight CI jobs install only pytest
    load_aiogram()


_load_aiogram_like_the_service()

# The app builds its engine from DATABASE_URL at import time. Point it at the
# test server before any app module loads, so no test can reach a database
# named in a developer's .env.
if os.environ.get("TEST_DATABASE_URL", "").strip():
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"].strip()

# Without a key the app writes a new one to .env. Parallel workers of a fresh checkout did that at the same moment,
# each replacing the key another had already signed its sessions with. A key a developer or CI sets is kept.
os.environ.setdefault("WEB_SECRET", "one-key-for-every-worker-of-this-test-run")

try:
    from tests import postgres_support  # must follow the DATABASE_URL override
except ModuleNotFoundError:
    # Lightweight CI jobs (the design-rule checks) install only pytest and run
    # no database test; everything else installs requirements-dev.txt.
    postgres_support = None
else:
    postgres_support.freeze_template_name()


@pytest.fixture(autouse=True)
def _fresh_return_limits() -> None:
    """Start every test with an unused allowance of bank returns.

    The limit counts calls per address and settlement for a minute, in the process. Every payment test uses
    settlement 1 from the same address, so tests that land on one worker used up each other's allowance.
    """
    limits = sys.modules.get("app.services.return_limits")
    if limits is not None:
        limits._calls.clear()


@pytest.fixture(autouse=True)
def _fresh_shop_settings() -> None:
    """Start every test without another test's shop settings.

    The app keeps a shop's settings in the process for some seconds. Tests write settings straight to their own
    database and share shop ids, so one could read what an earlier test on the same worker had left.
    """
    users = sys.modules.get("app.services.users")
    if users is not None:
        users.clear_settings_cache()


@pytest.fixture(autouse=True)
def _fresh_server_address() -> None:
    """Start every test without the server address an earlier test on the same worker looked up."""
    address = sys.modules.get("app.services.server_address")
    if address is not None:
        address.server_address.clear()


@pytest.fixture(autouse=True)
def _postgres_database_scope() -> Iterator[None]:
    """Drop the databases a test created through the scoped_* helpers when it ends."""
    if postgres_support is None:
        yield
        return
    scope = postgres_support.begin_scope()
    try:
        yield
    finally:
        _forget_app_engine_connections()
        postgres_support.end_scope(scope)


def _forget_app_engine_connections() -> None:
    """Drop the app engine's pooled connections; each test runs its own event loop.

    asyncpg connections belong to the loop that opened them, so a connection a
    test left in the pool would fail in the next test. close=False drops them
    without touching their (already closed) loop.
    """
    session_module = sys.modules.get("app.db.session")
    if session_module is not None:
        session_module.engine.sync_engine.dispose(close=False)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if postgres_support is not None:
        postgres_support.end_session()
