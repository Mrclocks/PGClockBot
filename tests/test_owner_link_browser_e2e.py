"""Real browser: «ساخت لینک اتصال تلگرام» must land on the one-time link page.

The link route is POST-only and answers with the page that shows the secret
once. Confirmed forms are normally sent with fetch() and then followed with a
GET to the response URL, which for this route is a 405 and a lost link. This
drives Chromium through the real edit-modal template and the real panel.js.
"""

from __future__ import annotations

import asyncio
import threading
import time
import socket
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

from tests.test_delete_reason_browser_e2e import _free_port, _launch
from types import SimpleNamespace

from tests.test_owner_telegram_link import SHOP, _render

ROOT = Path(__file__).resolve().parents[1]
LINK_PATH = f"/resellers/{SHOP}/owner-telegram-link"
LINK_MARKER = "olink_e2e_secret"

PAGE = """<!doctype html>
<html lang="fa" dir="rtl">
<head>
  <meta charset="utf-8" />
  <meta name="csrf-token" content="csrf-1" />
  <title>E2E owner link</title>
  <style>
    .ui-modal[hidden], .ui-modal:not(.open) { display: none !important; }
    .ui-modal.open { display: block !important; position: fixed; inset: 0; z-index: 9999; }
  </style>
</head>
<body>
  <div id="edit-body">__EDIT_BODY__</div>
  <div class="ui-modal" id="modal-confirm" hidden>
    <div class="ui-modal-panel" role="dialog" aria-modal="true" aria-labelledby="confirm-title">
      <h2 id="confirm-title">تأیید</h2>
      <form id="confirm-form" action="#" method="post" data-panel-validate="0" novalidate>
        <input type="hidden" name="csrf_token" value="csrf-1" />
        <p id="confirm-message"></p>
        <div id="confirm-reason-slot" hidden></div>
        <button type="submit" id="confirm-submit">تأیید</button>
        <button type="button" data-modal-close>بستن</button>
      </form>
    </div>
  </div>
  <script src="/static/panel.js"></script>
</body>
</html>
"""


class _Server:
    def __init__(self, page_html: str) -> None:
        self.port = _free_port()
        self.link_posts = 0
        app = FastAPI()
        app.mount("/static", StaticFiles(directory=str(ROOT / "app" / "web" / "static")), name="static")

        @app.get("/")
        async def home() -> HTMLResponse:
            return HTMLResponse(page_html)

        @app.post(LINK_PATH)
        async def issue_link() -> HTMLResponse:
            self.link_posts += 1
            return HTMLResponse(f'<!doctype html><html><body><input id="owner-cmd" value="/start {LINK_MARKER}">'
                                "</body></html>", headers={"Cache-Control": "no-store"})

        self._server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning"))
        self._thread = threading.Thread(target=lambda: asyncio.run(self._server.serve()), daemon=True)

    def __enter__(self) -> _Server:
        self._thread.start()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.1):
                    return self
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("e2e server failed to start")

    def __exit__(self, *_exc: object) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5)


class OwnerLinkBrowserE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except ImportError as exc:  # pragma: no cover
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc

    def test_confirmed_link_button_shows_the_one_time_page_without_a_get(self) -> None:
        from playwright.sync_api import sync_playwright

        edit_body = _render("_reseller_edit_body.html", user=SimpleNamespace(id=SHOP, telegram_id=-5, role="reseller"),
                            profile=SimpleNamespace(is_active=True, share_pg_panel_url=False),
                            needs_owner_link=True, feature_perms=[], selected_perms=set(), pg_roles=[])
        with _Server(PAGE.replace("__EDIT_BODY__", edit_body)) as server, sync_playwright() as p:
            browser = _launch(p)
            page = browser.new_page()
            link_gets: list[str] = []
            page.on("request", lambda req: link_gets.append(req.url)
                    if req.method == "GET" and LINK_PATH in req.url else None)
            page.goto(f"http://127.0.0.1:{server.port}/", wait_until="networkidle")

            page.click(f'form[action="{LINK_PATH}"] button[type="submit"]')
            page.wait_for_selector("#modal-confirm.open", timeout=8000)
            page.click("#confirm-submit")
            page.wait_for_selector("#owner-cmd", timeout=10000)

            self.assertEqual(page.input_value("#owner-cmd"), f"/start {LINK_MARKER}")
            self.assertEqual(link_gets, [])
            self.assertEqual(server.link_posts, 1)
            browser.close()


if __name__ == "__main__":
    unittest.main()
