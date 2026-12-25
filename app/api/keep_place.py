"""After an action the panel answers with the page the person was on, not with a bare list.

A route redirects to its own section (``/users?edit=57&ok=…``). When the action was sent from another list, or from the
same list with a filter and an order, that redirect loses the place. The browser names the page an action was sent from
in ``Referer``; this middleware puts the message on that page instead. It only ever moves between pages of the panel:
the referring address must be of the same host, and only its path and query are used.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.services.table_bulk import sanitize_return_to

MESSAGE_KEYS = ("ok", "err", "_")
# How an answer names the person whose window it reopens; the browser puts the windows back itself (window-place.js).
PERSON_KEYS = ("edit", "uid")
REDIRECTS = (302, 303)
_PERSON_ACTION = re.compile(r"^/(?:users|resellers)/(\d+)/")
_PERSON_PAGE = re.compile(r"^/(?:users|resellers)(?:/\d+(?:/edit)?)?$")
_ONE_PERSON = re.compile(r"^/(?:users|resellers)/\d+")


def place_after_action(action: str, location: str, came_from: str) -> str | None:
    """Where to land instead of ``location``, or None to leave the route's own answer alone.

    ``action`` is the path that was posted to and ``came_from`` the path and query of the page it was sent from.
    """
    target, origin = urlsplit(location), urlsplit(came_from)
    if target.scheme or target.netloc or target.fragment or origin.netloc or not origin.path.startswith("/"):
        return None
    answered = parse_qsl(target.query, keep_blank_values=True)
    message = [(key, value) for key, value in answered if key in MESSAGE_KEYS]
    if not any(key in {"ok", "err"} for key, _ in message):
        return None
    person = _PERSON_ACTION.match(action)
    is_about_person = person is not None and _PERSON_PAGE.match(target.path) is not None
    here = parse_qsl(origin.query, keep_blank_values=True)
    if origin.path == target.path:
        rest = [
            (key, value) for key, value in answered
            if key not in MESSAGE_KEYS and not (is_about_person and key in PERSON_KEYS and value == person.group(1))
        ]
        # An answer that names another tab, filter or window is on its way somewhere.
        if any(pair not in here for pair in rest):
            return None
    elif not is_about_person or _ONE_PERSON.match(origin.path):
        return None
    kept = urlencode([(key, value) for key, value in here if not (is_about_person and key == "edit")])
    base = sanitize_return_to(f"{origin.path}?{kept}" if kept else origin.path, default=target.path)
    return f"{base}{'&' if '?' in base else '?'}{urlencode(message, quote_via=quote)}"


def _same_host_place(headers: Headers) -> str | None:
    referer = urlsplit(headers.get("referer", ""))
    if not referer.netloc or referer.netloc != headers.get("host", ""):
        return None
    return f"{referer.path}?{referer.query}" if referer.query else referer.path


class KeepPlaceMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        came_from = _same_host_place(Headers(scope=scope)) if scope["type"] == "http" and scope["method"] == "POST" else None
        if came_from is None:
            await self.app(scope, receive, send)
            return

        async def send_to_place(message: Message) -> None:
            if message["type"] == "http.response.start" and message["status"] in REDIRECTS:
                headers = MutableHeaders(scope=message)
                place = place_after_action(scope["path"], headers.get("location", ""), came_from)
                if place is not None:
                    headers["location"] = place
            await send(message)

        await self.app(scope, receive, send_to_place)
