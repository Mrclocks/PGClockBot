"""Only the platform owner sees and answers the review after a restore."""

from __future__ import annotations

import re
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from starlette.testclient import TestClient

from app import config
from app.api import restore_review_pages as pages
from app.services.restore_review import REVIEW_PATH, review_waiting, save_review

OWNER = {"role": "admin", "org_depth": 0}
QUESTION = {"key": "missing:shop", "kind": "missing", "name": "shop", "services": 2, "was_deleted": False, "rows": [], "shown": ""}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(pages, "_is_owner", lambda staff: staff is OWNER)
    app = FastAPI()
    app.state.staff = OWNER

    async def require_staff(request: Request) -> dict:
        return request.app.state.staff

    async def get_db():
        yield AsyncMock()

    def render(_request, name, context):
        return HTMLResponse(f"{name} {[q['key'] for q in context['questions']]}")

    pages.register_restore_review_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    return TestClient(app, follow_redirects=False)


def test_the_owner_sees_what_is_open(client):
    save_review({"questions": [QUESTION]})
    assert "missing:shop" in client.get(REVIEW_PATH).text


def _page_request() -> Request:
    return Request({
        "type": "http", "method": "GET", "path": REVIEW_PATH, "raw_path": REVIEW_PATH.encode(), "query_string": b"",
        "scheme": "https", "http_version": "1.1", "headers": [(b"host", b"example.test")],
        "client": ("127.0.0.1", 1), "server": ("example.test", 443), "state": {},
    })


def test_the_page_draws_every_question_and_offers_its_answers():
    from app.api.app import render  # the whole panel: only this test needs it

    questions = [
        QUESTION, {**QUESTION, "key": "ended:<b>", "kind": "ended", "name": "<b>"},
        {**QUESTION, "key": "work:", "kind": "work", "name": "", "rows": [["orders", 1]], "shown": "cust1"},
    ]
    html = render(_page_request(), "restore_review.html", {
        "staff": OWNER, "questions": questions, "card": pages.restore_review_card({"questions": questions}),
        "panel_down": False, "facts": pages._facts({"periods": 2}, has_facts=True),
    }).body.decode()
    for choice in ("rebuild", "keep", "grace", "cut", "done", "again"):
        assert f'name="choice" value="{choice}"' in html
    assert "<bdi><b></bdi>" not in html
    assert 'id="page-more"' not in html
    assert re.search(r'<form method="post" action="/restore-review/finish" data-confirm="[^"]+"[^>]*class="ds page-act">', html)


def test_another_panel_is_explained_with_what_to_do_and_the_way_to_the_connection():
    from app.api.app import render  # the whole panel, as above

    questions = [{**QUESTION, "key": "panel:", "kind": "panel", "name": "", "services": 40, "found": 0}]
    html = render(_page_request(), "restore_review.html", {
        "staff": OWNER, "questions": questions, "card": pages.restore_review_card({"questions": questions}),
        "panel_down": False, "facts": [],
    }).body.decode()
    assert "پنل قبلی نیست" in html
    assert "از ۴۰ سرویس فعال، ۰ تا" in html
    assert "اول بکاپ خود پاسارگارد" in html
    assert 'href="/settings?tab=bot"' in html
    assert 'name="choice" value="accept"' in html


def test_plans_without_their_group_say_how_many_are_linked_and_how_many_go_off_sale():
    from app.api.app import render  # the whole panel, as above

    rows = [["plans", 1, "groups", "1", "7"], ["plans", 2, "groups", "2", ""]]
    question = {**QUESTION, "key": "plans:", "kind": "plans", "name": "", "rows": rows, "shown": "<b>VIP</b>"}
    for fixable, is_offered in ((1, True), (0, False)):
        questions = [{**question, "fixable": fixable}]
        html = render(_page_request(), "restore_review.html", {
            "staff": OWNER, "questions": questions, "card": pages.restore_review_card({"questions": questions}),
            "panel_down": False, "facts": [],
        }).body.decode()
        assert ('value="relink"' in html) is is_offered
        assert ("۱ پلن دیگر هم‌نام ندارد" in html) is is_offered
        assert 'value="off"' in html and "&lt;b&gt;VIP&lt;/b&gt;" in html


def test_without_a_review_the_page_leads_home(client):
    assert client.get(REVIEW_PATH).headers["location"] == "/home"


def test_other_staff_see_a_notice_and_may_decide_nothing(client):
    save_review({"questions": [QUESTION]})
    client.app.state.staff = {"role": "reseller"}
    page = client.get(REVIEW_PATH)
    assert (page.status_code, "missing:shop" in page.text) == (503, False)
    for path in ("/check", "/finish", "/decide"):
        assert client.post(REVIEW_PATH + path, data={"key": "missing:shop", "choice": "keep"}).status_code == 403
    assert review_waiting()


def test_a_failed_decision_keeps_the_question_and_hides_the_detail(client):
    save_review({"questions": [QUESTION]})
    with patch.object(pages, "decide", AsyncMock(side_effect=RuntimeError("password=hunter2"))), patch.object(pages, "get_pg"):
        answer = client.post(REVIEW_PATH + "/decide", data={"key": "missing:shop", "choice": "rebuild"})
    assert "err=" in answer.headers["location"]
    assert "hunter2" not in answer.headers["location"]
    assert review_waiting()


def test_the_last_answer_leads_home(client):
    save_review({"questions": [QUESTION]})
    with patch.object(pages, "get_pg"):
        answer = client.post(REVIEW_PATH + "/decide", data={"key": "missing:shop", "choice": "keep"})
    assert answer.headers["location"].startswith("/home?ok=")
    assert not review_waiting()
