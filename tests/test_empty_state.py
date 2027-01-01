"""Empty lists say why they are empty and offer the page's create action only to who may use it (DESIGN_SYSTEM.md §6-3)."""

from __future__ import annotations

import re
import unittest
from types import SimpleNamespace

from app.api.app import render as app_render
from app.services.broadcast_changes import ChangeView
from app.services.trial_offer import PLACEMENT_LABELS as TRIAL_PLACEMENT_LABELS
from tests.test_marketing_nav import OWNER, _page, _request
from tests.test_page_header import ENV


def render(body: str) -> str:
    return ENV.from_string('{% from "macros.html" import empty_state %}' + body).render().strip()


def empty_rows(html: str) -> list[str]:
    return re.findall(r'<tr class="table-empty">.*?</tr>', html, re.S)


class EmptyStateMacroTests(unittest.TestCase):
    def test_a_table_row_spans_the_columns_and_carries_the_marker(self) -> None:
        html = render("{{ empty_state('سفارشی نیست', 'card', colspan=9) }}")
        self.assertRegex(html, r'^<tr class="table-empty"><td colspan="9">')
        self.assertIn('class="empty-state-text">سفارشی نیست<', html)
        self.assertIn("<svg", html)

    def test_outside_a_table_it_is_a_block(self) -> None:
        html = render("{{ empty_state('خالی') }}")
        self.assertTrue(html.startswith('<div class="empty-state" data-kind="start">'))

    def test_the_action_needs_a_label_and_a_target(self) -> None:
        self.assertNotIn("<button", render("{{ empty_state('x', action_modal='m') }}"))
        self.assertNotIn("<button", render("{{ empty_state('x', action_label=None, action_modal='m') }}"))
        self.assertRegex(render("{{ empty_state('x', action_label='ساخت', action_modal='m') }}"), r'data-modal-open="m">(?:\{\{[^}]*\}\}|<svg[^>]*>.*?</svg>)?ساخت</button>')
        self.assertRegex(render("{{ empty_state('x', action_label='ساخت', action_href='/new') }}"), r'<a class="btn" href="/new">(?:<svg[^>]*>.*?</svg>)?ساخت</a>')

    def test_the_kind_tells_not_started_from_not_found_from_all_done(self) -> None:
        kinds = {
            "start": "{{ empty_state('x', 'gift', hint='برای هدیه') }}", "search": "{{ empty_state('x', 'gift', undo_label='پاک کردن', undo_href='/a') }}",
            "done": "{{ empty_state('x', kind='done') }}", "small": "{{ empty_state('x', small=true) }}",
        }
        seen = {kind: render(body) for kind, body in kinds.items()}
        for kind, html in seen.items():
            with self.subTest(kind=kind):
                self.assertIn(f'data-kind="{kind}"', html)
                self.assertEqual("upload-art" in html, kind != "small")
        front = {kind: re.findall(r'<i class="tile--(\w+)"', html)[-1] for kind, html in seen.items() if kind != "small"}
        self.assertEqual(front, {"start": "red", "search": "gray", "done": "green"})
        self.assertIn(">برای هدیه</p>", seen["start"])

    def test_text_and_labels_are_escaped(self) -> None:
        html = render("{{ empty_state('<b>x</b>', action_label='<i>y</i>', action_modal='m') }}")
        self.assertNotIn("<b>x</b>", html)
        self.assertNotIn("<i>y</i>", html)


class TicketListTests(unittest.TestCase):
    def tickets(self, **ctx: object) -> str:
        base = {"panel_tickets": [], "tg_rows": [], "show_tg": False, "can_create": False, "is_owner": True,
                "status_labels": {}, "priority_labels": {}, "priority_badge": {}, "status_badge": {}}
        return _page("tickets.html", "/tickets", OWNER, **{**base, **ctx})

    def test_an_empty_panel_list_is_one_empty_row(self) -> None:
        rows = empty_rows(self.tickets())
        self.assertEqual(len(rows), 1)
        self.assertIn('colspan="8"', rows[0])

    def test_the_create_action_follows_the_create_permission(self) -> None:
        self.assertNotIn('data-modal-open="modal-ticket-new"', empty_rows(self.tickets(can_create=False))[0])
        self.assertIn('data-modal-open="modal-ticket-new"', empty_rows(self.tickets(can_create=True))[0])

    def test_two_lists_each_have_their_own_heading(self) -> None:
        ticket = SimpleNamespace(id=1, subject="s", priority="normal", status="open", opener_label="x",
                                 updated_at=None, created_at=None, unread=False)
        both = self.tickets(show_tg=True, panel_tickets=[ticket])
        self.assertIn(">تیکت‌های مشتری‌ها</h2>", both)
        self.assertIn(">تیکت‌های نماینده‌ها و ادمین‌ها</h2>", both)
        self.assertNotIn(">تیکت‌های نماینده‌ها و ادمین‌ها</h2>", self.tickets(show_tg=False))
        # Without a panel ticket the owner of customer tickets sees one empty list, not two.
        self.assertEqual(len(empty_rows(self.tickets(show_tg=True))), 1)

    def test_a_list_with_rows_has_no_empty_row(self) -> None:
        ticket = SimpleNamespace(id=1, subject="s", priority="normal", status="open", opener_label="x",
                                 updated_at=None, created_at=None, unread=False)
        self.assertEqual(empty_rows(self.tickets(panel_tickets=[ticket])), [])


class BroadcastResultTests(unittest.TestCase):
    """The page of one group message never says everybody got it while it is still waiting."""

    def page(self, *, is_sending: bool, ok_count: int) -> str:
        log = SimpleNamespace(id=1, retry_of_id=None, total=54, ok_count=ok_count, fail_count=0, review_count=0, status="queued",
                              created_at=None, created_by="", text="سلام")
        return _page("broadcast_detail.html", "/broadcast/history/1", OWNER, page_path="/broadcast", audience_label="همه", status_labels={},
                     report=SimpleNamespace(log=log, reasons=[], unrecorded=0), is_sending=is_sending, unknown_kind=None, retry=None,
                     scheduled_for="", change=ChangeView(reachable=0, last=None), change_labels={})

    def test_a_queued_message_has_not_reached_everybody(self) -> None:
        self.assertIn("ارسال هنوز تمام نشده", self.page(is_sending=True, ok_count=0))
        self.assertNotIn("همهٔ پیام‌ها رسید", self.page(is_sending=True, ok_count=20))
        self.assertNotIn("همهٔ پیام‌ها رسید", self.page(is_sending=False, ok_count=0))
        self.assertIn("همهٔ پیام‌ها رسید", self.page(is_sending=False, ok_count=54))


class PlansCountTests(unittest.TestCase):
    """The fixed-plan counter and the empty message come from the same list; the built-in rows are not counted."""

    def plans_page(self, plans: list) -> str:
        return _page(
            "plans.html", "/plans", OWNER, plans=plans, values={}, trial_placement_labels=TRIAL_PLACEMENT_LABELS
        )

    def test_no_fixed_plan_offers_to_add_one(self) -> None:
        html = self.plans_page([])
        row = empty_rows(html)[0]
        self.assertIn("هنوز پلن ثابتی نساخته‌اید<", row)
        self.assertIn('data-modal-open="modal-plan-unified"', row)

    def test_a_panel_that_does_not_answer_is_said_once(self) -> None:
        request = _request("/plans")
        request.state.pg_read_budget = SimpleNamespace(failure="timeout")
        said = {}
        for name, error in {"with the plans' own warning": "پاسارگارد به‌موقع جواب نداد.", "without it": None}.items():
            ctx = {"staff": OWNER, "plans": [], "values": {}, "trial_placement_labels": TRIAL_PLACEMENT_LABELS, "pg_error": error}
            html = app_render(request, "plans.html", ctx).body.decode()
            said[name] = ("data-pg-connection-notice" in html, "پلن ذخیره می‌شود" in html)
        self.assertEqual(said, {"with the plans' own warning": (False, True), "without it": (True, False)})


if __name__ == "__main__":
    unittest.main()
