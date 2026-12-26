"""Only the platform owner sees and answers the review after a restore."""

from __future__ import annotations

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
