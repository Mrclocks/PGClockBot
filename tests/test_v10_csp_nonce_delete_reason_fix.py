"""Regression: CSP nonce injection + delete-reason extraction (v10 panel fixes)."""

from __future__ import annotations

import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient
from jinja2 import DictLoader, Environment
from markupsafe import Markup

from app.services.csp_nonce import ScriptNonceExtension, add_nonce_to_script_tags, set_request_nonce
from app.services.delete_reason import delete_reason_too_short, extract_delete_reason

ROOT = Path(__file__).resolve().parents[1]


HOSTILE = "<script>steal()</script>"


def panel_app(templates: dict[str, str]) -> FastAPI:
    """A panel-like app whose templates nonce their own script tags."""
    env = Environment(loader=DictLoader(templates), autoescape=True, extensions=[ScriptNonceExtension])
    app = FastAPI()

    @app.middleware("http")
    async def nonce(request: Request, call_next):
        set_request_nonce(request.query_params.get("n", ""))
        return await call_next(request)

    @app.get("/page")
    def page():
        return HTMLResponse(env.get_template("page").render(raw=Markup(HOSTILE)))

    return app


class CspNonceInjectionTests(unittest.TestCase):
    def get(self, templates: dict[str, str], nonce: str = "abc") -> str:
        return TestClient(panel_app(templates)).get("/page", params={"n": nonce}).text

    def test_template_scripts_get_the_nonce_and_injected_ones_do_not(self):
        out = self.get({"page": "<script>var a=1</script><script src='/static/p.js' defer></script>{{ raw }}"})
        self.assertIn('<script nonce="abc">var a=1</script>', out)
        self.assertIn("defer nonce=\"abc\">", out)
        self.assertIn(HOSTILE, out)

    def test_a_tag_that_already_has_a_nonce_is_kept(self):
        self.assertEqual(self.get({"page": '<script nonce="keep">1</script>'}), '<script nonce="keep">1</script>')

    def test_includes_and_macros_without_page_context_get_the_nonce(self):
        out = self.get({
            "page": "{% import 'm' as m %}{{ m.box() }}{% include 'part' %}",
            "m": "{% macro box() %}<script>1</script>{% endmacro %}",
            "part": "<script>2</script>",
        })
        self.assertEqual(out.count('<script nonce="abc">'), 2)

    def test_concurrent_requests_keep_their_own_nonce(self):
        client = TestClient(panel_app({"page": "<script>1</script>"}))
        with ThreadPoolExecutor(8) as pool:
            pages = list(pool.map(lambda i: client.get("/page", params={"n": f"n{i}"}).text, range(40)))
        self.assertEqual(pages, [f'<script nonce="n{i}">1</script>' for i in range(40)])

    def test_every_panel_template_script_is_nonced(self):
        for path in sorted((ROOT / "app/web/templates").glob("*.html")):
            source = add_nonce_to_script_tags(path.read_text(encoding="utf-8"))
            for tag in re.findall(r"<script\b[^>]*>", source, re.I):
                with self.subTest(template=path.name, tag=tag[:60]):
                    self.assertIn("nonce", tag)

    def test_no_inline_onclick_in_reseller_settings(self):
        html = (ROOT / "app/web/templates/reseller_settings.html").read_text(encoding="utf-8")
        self.assertNotIn("onclick=", html)
        self.assertIn("data-clear-and-submit", html)
        self.assertIn("data-clear-fields", html)
        js = (ROOT / "app/web/static/panel.js").read_text(encoding="utf-8")
        self.assertIn("data-clear-and-submit", js)



class DeleteReasonExtractionTests(unittest.TestCase):
    def test_prefers_reason_then_confirm_reason(self):
        self.assertEqual(extract_delete_reason({"reason": "abc"}), "abc")
        self.assertEqual(
            extract_delete_reason({"reason": "", "confirm_reason": "حذف تست"}),
            "حذف تست",
        )
        self.assertEqual(extract_delete_reason({}), "")

    def test_filled_then_empty_reason_does_not_shadow(self):
        """Starlette FormData.get is last-wins — empty trailing reason must not win."""
        from starlette.datastructures import FormData

        form = FormData(
            [
                ("reason", "حذف به دلیل تست کاربر"),
                ("reason", ""),
                ("confirm_reason", ""),
            ]
        )
        self.assertEqual(extract_delete_reason(form), "حذف به دلیل تست کاربر")
        self.assertFalse(delete_reason_too_short(extract_delete_reason(form)))

        form2 = FormData([("reason", ""), ("reason", "abc")])
        self.assertEqual(extract_delete_reason(form2), "abc")

        form3 = FormData([("reason", ""), ("confirm_reason", "حذف نماینده")])
        self.assertEqual(extract_delete_reason(form3), "حذف نماینده")

    def test_too_short(self):
        self.assertTrue(delete_reason_too_short("ab"))
        self.assertFalse(delete_reason_too_short("abc"))
        self.assertFalse(delete_reason_too_short("حذف"))

    def test_users_delete_uses_helper(self):
        src = (ROOT / "app/api/user_list_pages.py").read_text(encoding="utf-8")
        self.assertIn("extract_delete_reason", src)
        self.assertIn("delete_reason_too_short", src)

    def test_panel_js_root_fixes_delete_reason(self):
        js = (ROOT / "app/web/static/panel.js").read_text(encoding="utf-8")
        # v9-compatible in-place update + IME-safe validation + native submit after confirm
        self.assertIn("update existing hidden reason in place", js)
        self.assertIn("form.id === 'confirm-form'", js)
        # The too-short error names the modal's own reason label («علت تمدید», «علت حذف», ...).
        self.assertIn("activeReasonLabel + ' باید حداقل '", js)
        self.assertNotIn('minlength="', js[js.find("setupPanelConfirm") : js.find("Normalize Persian")])
        self.assertIn("compositionend", js)
        self.assertIn("confirm_reason", js)
        self.assertIn("stack: true", js)
        self.assertIn("novalidate", js)

    def test_templates_may_have_empty_reason_placeholder_updated_in_place(self):
        """v9 style: empty hidden reason is OK because applyReason updates it in place."""
        js = (ROOT / "app/web/static/panel.js").read_text(encoding="utf-8")
        self.assertIn("update existing hidden reason in place", js)
        card = (ROOT / "app/web/templates/_user_card_actions.html").read_text(encoding="utf-8")
        delete = card.split("/users/{{ user.id }}/delete", 1)[1].split("</form>", 1)[0]
        self.assertIn('name="reason"', delete)
        self.assertIn('data-confirm-reason="1"', delete)


if __name__ == "__main__":
    unittest.main()
