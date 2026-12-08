"""CSRF double-submit token helpers and the installer's version pin."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from app.services.csrf import (
    CSRF_COOKIE,
    csrf_tokens_match,
    ensure_csrf_token,
    new_csrf_token,
)

ROOT = Path(__file__).resolve().parents[1]


def test_csrf_tokens_match_rejects_empty_and_mismatch():
    tok = new_csrf_token()
    assert csrf_tokens_match(tok, tok)
    assert not csrf_tokens_match(tok, tok + "x")
    assert not csrf_tokens_match("", tok)
    assert not csrf_tokens_match(tok, "")


def test_ensure_csrf_token_reuses_cookie():
    req = MagicMock()
    req.cookies = {CSRF_COOKIE: "abc123_cookie_token_value_here"}
    req.state = MagicMock()
    req.state.csrf_token = None
    assert ensure_csrf_token(req) == "abc123_cookie_token_value_here"


def test_get_sh_supports_ref_pin():
    src = (ROOT / "get.sh").read_text(encoding="utf-8")
    assert "PGCLOCK_REF" in src
    assert "REMOTE_REF" in src
