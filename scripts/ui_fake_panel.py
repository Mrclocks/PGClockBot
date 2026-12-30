#!/usr/bin/env python3
"""A local stand-in for the PasarGuard panel that answers every request the same way.

The UI regression run (scripts/ui_regression.sh) must see the same panel state on every run.
A refused connection counts as an outage and, after a few, pauses panel reads and adds a banner
part-way through a crawl. This server always answers: a login token, an admin, the users of the
sample representatives, and 404 for everything else. An HTTP answer is not a transport failure, so pages keep showing the same
"panel data unavailable" state for the same sections on every run.

Usage: python scripts/ui_fake_panel.py PORT
"""

from __future__ import annotations

import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

ANSWERS = {
    ("POST", "/api/admin/token"): (200, {"access_token": "ui-regression-token", "token_type": "bearer"}),
    ("GET", "/api/admin"): (200, {"username": "ui-regression", "is_sudo": True, "is_disabled": False}),
}
USER_ACTIONS = ("create", "read", "update", "delete", "reset_usage", "revoke_sub")
SHOP_ROLE = {"id": 5, "name": "representative", "is_owner": False, "limits": {}, "access": {},
             "permissions": {"users": dict.fromkeys(USER_ACTIONS, True), "hwids": {"read": True},
                             "groups": {"read_simple": True}, "templates": {"read_simple": True}}}
# The representatives of the sample data (ui_fixture.py): their own pages open only while their panel account does.
SHOP_ADMINS = [
    {"id": number, "username": name, "is_sudo": False, "is_disabled": False, "users_usage": 0, "total_users": 0,
     "role": SHOP_ROLE}
    for number, name in enumerate(("shop_payg", "shop_fixed", "shop_child"), start=2)
]
ANSWERS[("GET", "/api/admins")] = (200, SHOP_ADMINS)
ANSWERS[("GET", "/api/admin-role/5")] = (200, SHOP_ROLE)
ANSWERS[("GET", "/api/groups/simple")] = (200, {"groups": [{"id": 1, "name": "عمومی"}, {"id": 2, "name": "VIP"}]})
ANSWERS[("GET", "/api/user_templates/simple")] = (200, {"templates": [{"id": 1, "name": "یک ماهه"}]})
NOT_FOUND = (404, {"detail": "Not Found"})
TOKEN_PREFIX = "ui-shop-token:"
GB, DAY = 1024**3, 86400


def _user(number: int, admin: str, name: str, status: str, used: int, limit: int, days: int | None) -> dict[str, object]:
    expire = None if days is None else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + days * DAY))
    return {"id": number, "username": name, "status": status, "used_traffic": used * GB, "data_limit": limit * GB or None,
            "expire": expire, "group_ids": [1], "admin": {"username": admin}, "note": "", "hwid_limit": None,
            "subscription_url": f"https://sub.example.com/sub/{name}", "created_at": "2026-01-01T00:00:00Z"}


# Subscriptions of the representatives: one of a bot customer, the others made straight on the panel.
SHOP_USERS = [
    _user(901, "shop_fixed", "ali_home", "active", 12, 30, 5),
    _user(902, "shop_fixed", "a_very_long_subscription_name_for_a_small_phone_2026", "limited", 50, 50, 6),
    _user(903, "shop_fixed", "reza.office", "expired", 8, 20, -3),
    _user(904, "shop_fixed", "sara-tv", "disabled", 0, 0, None),
    _user(911, "shop_child", "child_user_1", "active", 2, 10, 25),
]
# What the owner's account reads: a user of its own, made straight on the panel, the newest one the bot sold (its
# link gives the subscription address on the connection page), and those of every shop.
OWNER_USERS = [_user(921, "ui-regression", "clk_8f3a2", "active", 4, 40, 12),
               _user(592, "ui-regression", "trial_2", "active", 1, 5, 3), *SHOP_USERS]


def _users_answer(users: list[dict[str, object]], path: str, status: str = "") -> tuple[int, object] | None:
    if path == "/api/users":
        users = [user for user in users if status in ("", user["status"])]
        return 200, {"users": users, "total": len(users)}
    if path.startswith("/api/user/by-id/"):
        return next(((200, user) for user in users if path.endswith(f"/{user['id']}")), None)
    return None


def _shop_answer(admin: str, path: str, status: str) -> tuple[int, object] | None:
    """What a representative's own panel account reads: itself and its own users."""
    if path == "/api/admin":
        return 200, next(row for row in SHOP_ADMINS if row["username"] == admin)
    return _users_answer([user for user in SHOP_USERS if user["admin"] == {"username": admin}], path, status)


class Handler(BaseHTTPRequestHandler):
    def _answer(self) -> None:
        sent = self.rfile.read(int(self.headers.get("content-length") or 0)).decode("utf-8", "replace")
        path, _, query = self.path.partition("?")
        asked = parse_qs(query).get("status", [""])[0]
        status, body = ANSWERS.get((self.command, path), NOT_FOUND)
        shops = {str(row["username"]) for row in SHOP_ADMINS}
        bearer = (self.headers.get("authorization") or "").removeprefix("Bearer ")
        if path == "/api/admin/token" and (name := parse_qs(sent).get("username", [""])[0]) in shops:
            body = {"access_token": TOKEN_PREFIX + name, "token_type": "bearer"}
        elif bearer.startswith(TOKEN_PREFIX):
            status, body = (self.command == "GET" and _shop_answer(bearer.removeprefix(TOKEN_PREFIX), path, asked)) or (status, body)
        elif self.command == "GET":
            status, body = _users_answer(OWNER_USERS, path, asked) or (status, body)
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _answer

    def log_message(self, *_args: object) -> None:
        return


def main() -> int:
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
