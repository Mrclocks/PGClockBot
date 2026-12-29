"""A small HTTPS server on port 443 for the domain of the bot this install was moved from.

The panel usually has another port, while the links customers saved have none. This server answers those links
and nothing else. A panel that is itself on port 443 picks the certificate by the name the visitor asks for.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import socket
import ssl
from collections.abc import AsyncIterator, Iterator

import uvicorn
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.old_link_pages import register_old_link_routes
from app.config import get_settings
from app.db.session import SessionLocal
from app.services.old_links_domain import load_context, own_certificate, read_domain, served_certificate

logger = logging.getLogger(__name__)

HTTPS_PORT = 443
STOP_SECONDS = 5.0
PORT_TAKEN = "پورت ۴۴۳ دست برنامهٔ دیگری روی همین سرور است؛ آن را آزاد کنید و دوباره وصل کنید."
PORT_DENIED = "سرویس اجازهٔ پورت ۴۴۳ را ندارد؛ یک بار «sudo pgclock update» را روی سرور اجرا کنید."
NOT_STARTED = "پورت ۴۴۳ باز نشد؛ لاگ سرویس را ببینید."


class _QuietServer(uvicorn.Server):
    """Runs beside the panel's server, which alone listens to the signals that end the process."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


async def _session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


def links_app() -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    register_old_link_routes(app, get_db=_session)
    return app


def _open_port(host: str) -> socket.socket:
    listener = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((host, HTTPS_PORT))
    except OSError:
        listener.close()
        raise
    return listener


class OldLinksServer:
    def __init__(self) -> None:
        self._server: _QuietServer | None = None
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self.error = ""

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def restart(self) -> None:
        """Serve what is connected now; ``error`` says why it could not."""
        async with self._lock:
            await self._stop()
            self.error = ""
            settings = get_settings()
            files = await asyncio.to_thread(served_certificate)
            if files is None or settings.web_port == HTTPS_PORT:
                return
            try:
                listener = _open_port(settings.web_host)
            except OSError as exc:
                self.error = PORT_DENIED if isinstance(exc, PermissionError) else (
                    PORT_TAKEN if exc.errno == errno.EADDRINUSE else NOT_STARTED)
                logger.warning("port 443 for the old bot's links did not open: %s", exc)
                return
            # The ids in these addresses open a customer's service, so requests are not logged.
            config = uvicorn.Config(
                links_app(), log_config=None, access_log=False, lifespan="off",
                ssl_certfile=str(files[0]), ssl_keyfile=str(files[1]),
            )
            self._server = _QuietServer(config)
            self._task = asyncio.create_task(self._server.serve(sockets=[listener]), name="old-links-server")
            self._task.add_done_callback(self._ended)

    def _ended(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled() and task.exception() is not None:
            self.error = NOT_STARTED
            logger.error("the server of the old bot's links stopped", exc_info=task.exception())

    async def _stop(self) -> None:
        if self._server is None or self._task is None:
            return
        self._server.should_exit = True
        done, _pending = await asyncio.wait({self._task}, timeout=STOP_SECONDS)
        if not done:
            self._task.cancel()
            await asyncio.wait({self._task})
        self._server = self._task = None

    async def stop(self) -> None:
        async with self._lock:
            await self._stop()


old_links_server = OldLinksServer()


def serve_old_domain(panel_context: ssl.SSLContext) -> None:
    """For a panel on port 443: visitors of the old domain get that domain's certificate."""
    files = own_certificate()
    if files is None:
        return
    domain = read_domain()["domain"]
    cached: dict[int, ssl.SSLContext] = {}

    def choose(connection: ssl.SSLObject, name: str | None, _context: ssl.SSLContext) -> None:
        if (name or "").lower() != domain:
            return
        try:
            changed = files[0].stat().st_mtime_ns
            if changed not in cached:
                context = load_context(files)
                cached.clear()
                cached[changed] = context
        except (OSError, ssl.SSLError):
            logger.warning("the old bot's certificate was not read", exc_info=True)
            return
        connection.context = cached[changed]

    panel_context.sni_callback = choose
