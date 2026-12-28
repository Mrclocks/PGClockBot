"""What staff see when none of the PasarGuard pages can open for them.

The page says why and leaves the session alone: an unreachable PasarGuard is not a reason to sign anyone out.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import Response

from app.api.status_render import render_status_page
from app.py_compat import StrEnum
from app.services.identity_chrome import resolve_staff_home

# The page a role lands on, first match wins.
_LANDING_PAGES = (
    ("pg_overview", "/pg"),
    ("pg_users", "/pg/users"),
    ("pg_templates", "/pg/templates"),
    ("pg_groups", "/pg/groups"),
    ("pg_hosts", "/pg/hosts"),
    ("pg_nodes", "/pg/nodes"),
    ("pg_inbounds", "/pg/inbounds"),
)


class PgBlock(StrEnum):
    NOT_LINKED = "not_linked"  # the account has no PasarGuard admin
    UNREADABLE = "unreadable"  # PasarGuard did not answer or refused the login, so the role is unknown
    NO_PAGES = "no_pages"  # the role was read and opens no page here


_TEXTS = {
    PgBlock.NOT_LINKED: (
        "پاسارگارد وصل نیست",
        "حساب شما هنوز به پاسارگارد وصل نشده است. از مدیر پنل بخواهید آن را وصل کند.",
    ),
    PgBlock.UNREADABLE: (
        "اتصال به پاسارگارد برقرار نشد",
        "پاسارگارد جواب نداد یا ورود حساب شما را نپذیرفت. کمی بعد دوباره تلاش کنید و اگر ماند، به مدیر پنل خبر دهید.",
    ),
    PgBlock.NO_PAGES: (
        "به این بخش دسترسی ندارید",
        "نقش شما در پاسارگارد این بخش را باز نمی‌کند. اگر لازمش دارید، به مدیر پنل بگویید.",
    ),
}


class PgPagesUnavailable(Exception):
    """Raised for a signed-in person when there is no PasarGuard page to send them to."""

    def __init__(self, staff: Mapping[str, Any]) -> None:
        self.block = pg_block(staff)
        self.has_home = resolve_staff_home(staff)[0] == "template"
        super().__init__(self.block.value)


def live_pg_home(features: Collection[str]) -> str | None:
    """The first PasarGuard page these permissions open, or ``None``."""
    return next((path for key, path in _LANDING_PAGES if key in features), None)


def pg_block(staff: Mapping[str, Any]) -> PgBlock:
    if not staff.get("pg_admin_username"):
        return PgBlock.NOT_LINKED
    # The role is attached only after PasarGuard answered with it on this request.
    return PgBlock.NO_PAGES if staff.get("pg_role") else PgBlock.UNREADABLE


def register_pg_no_access(app: FastAPI) -> None:
    @app.exception_handler(PgPagesUnavailable)
    async def pg_pages_unavailable(request: Request, exc: PgPagesUnavailable) -> Response:
        title, message = _TEXTS[exc.block]
        # Without a home of their own the other way out is signing out, which asks first.
        way_out = ("/home", "صفحهٔ اول") if exc.has_home else ("/logout", "خروج")
        unreadable = exc.block is PgBlock.UNREADABLE
        primary = ("/pg", "تلاش دوباره") if unreadable else way_out
        secondary = way_out if unreadable else (None, "")
        return render_status_page(
            request,
            kind="warn",
            http_status=HTTPStatus.SERVICE_UNAVAILABLE if unreadable else HTTPStatus.FORBIDDEN,
            title=title,
            message=message,
            watermark="",
            kicker="پاسارگارد",
            primary_href=primary[0],
            primary_label=primary[1],
            secondary_href=secondary[0],
            secondary_label=secondary[1],
            footer="از حساب خود خارج نشده‌اید و بقیهٔ بخش‌های پنل کار می‌کند." if exc.has_home
            else "از حساب خود خارج نشده‌اید.",
        )
