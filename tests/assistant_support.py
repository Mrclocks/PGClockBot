"""A shop with customers, services, orders, payments and tickets, and an AI provider made of canned replies."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import httpx

from app.db.models import AssistantModel, BotUser, Order, Payment, Plan, Role, Ticket, UserService
from app.services import assistant_chat, assistant_providers, assistant_settings
from app.services.assistant_chat import Asker
from app.services.assistant_queries import Place, ToolScope
from app.services.secret_box import encrypt_secret
from app.services.users import clear_settings_cache, set_setting
from tests.postgres_support import PostgresTestCase, add_rows

SHOP = 2
API_KEY = "sk-test-SECRET-0001"
BACKUP_KEY = "sk-test-SECRET-0002"
TOKEN = "PlatformTokenAbcdef0123456789ABCDEF-_xyz"
PLACES = [Place("کارت بانکی", "تنظیمات مالی", "/finance?tab=settings")]
OWNER_STAFF = {
    "role": "admin", "id": 1, "bot_user_id": 1, "username": "owner", "org_principal_id": 1, "org_depth": 0,
    "org_parent_id": None, "org_status": "active",
}
Reply = dict | int | Callable[[dict], dict]


def say(text: str) -> dict:
    """An Anthropic answer that ends the turn."""
    return {
        "stop_reason": "end_turn", "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": 100, "output_tokens": 20},
    }


def use(name: str, arguments: object, call_id: str = "call_1") -> dict:
    return {
        "stop_reason": "tool_use",
        "content": [
            {"type": "thinking", "thinking": "", "signature": "signed"},
            {"type": "tool_use", "id": call_id, "name": name, "input": arguments},
        ],
        "usage": {"input_tokens": 100, "output_tokens": 30},
    }


class FakeProvider:
    """Answers requests from ``replies`` in order; a number is an HTTP error with that status."""

    def __init__(self, *replies: Reply) -> None:
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []

    @property
    def bodies(self) -> list[dict]:
        return [json.loads(request.content) for request in self.requests]

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if callable(reply):
            reply = reply(json.loads(request.content or b"{}"))
        if isinstance(reply, int):
            headers = {"location": "https://elsewhere.example/"} if 300 <= reply < 400 else {}
            return httpx.Response(reply, headers=headers, json={"error": {"type": "boom", "message": "provider detail"}})
        return httpx.Response(200, json=reply)

    def patch(self):
        def client(_route: object, **options: object) -> httpx.AsyncClient:
            return httpx.AsyncClient(transport=httpx.MockTransport(self._answer), **options)

        return patch.object(assistant_providers, "route_http_client", client)


def service(service_id: int, owner: int, name: str, **values: object) -> UserService:
    return UserService(id=service_id, bot_user_id=owner, pg_username=name, **values)


class AssistantCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        assistant_settings.invalidate_cache()
        self.addCleanup(assistant_settings.invalidate_cache)
        self.addCleanup(assistant_providers._no_effort.clear)
        self.addCleanup(assistant_chat._in_work.clear)
        self.addCleanup(clear_settings_cache)
        now = datetime.now(timezone.utc)
        gb = 1024**3
        async with self.Session() as session:
            await add_rows(session, [
                BotUser(id=1, telegram_id=100001, referral_code="a", full_name="علی رضایی", username="ali_r"),
                BotUser(id=SHOP, telegram_id=100002, referral_code="b", role=Role.RESELLER.value, full_name="فروشگاه آریا"),
                BotUser(id=3, telegram_id=100003, referral_code="c", full_name="علی مشتری آریا", reseller_id=SHOP),
                BotUser(id=4, telegram_id=100004, referral_code="d", full_name="مینا مسدود", is_blocked=True),
                service(10, 1, "ali_22", quota_expire_at=now + timedelta(days=2), quota_status="active",
                        activity_used_bytes=17 * gb, activity_limit_bytes=20 * gb, subscription_token=TOKEN),
                service(11, 1, "ali_home", quota_expire_at=now + timedelta(days=40), quota_status="active"),
                service(12, 1, "ali_old", quota_expire_at=now - timedelta(days=3), quota_status="expired"),
                service(13, 3, "aria_svc", quota_expire_at=now + timedelta(days=2), shop_id=SHOP),
                Order(id=70, user_id=1, amount=145000, status="delivered", delivered_at=now),
                Order(id=71, user_id=1, amount=60000, status="cancelled"),
                Order(id=72, user_id=3, amount=99000, status="delivered", reseller_id=SHOP),
                Payment(id=80, user_id=1, order_id=70, amount=145000, status="approved"),
                Payment(id=81, user_id=1, amount=50000, is_wallet_topup=True, receipt_at=now),
                Payment(id=82, user_id=3, order_id=72, amount=99000, receipt_at=now),
                Ticket(id=90, user_id=1, subject="کندی سرعت"),
                Ticket(id=91, user_id=3, subject="کندی در آریا", reseller_id=SHOP),
                Plan(id=50, name="یک ماهه ۳۰ گیگ", price=150000, duration_days=30, data_limit_gb=30),
                Plan(id=51, name="پلن قدیمی", price=90000, duration_days=30, data_limit_gb=0, is_active=False),
                Plan(id=52, name="پلن آریا", price=70000, duration_days=30, data_limit_gb=10, owner_reseller_id=SHOP),
            ])
            await session.commit()
        self.asker = Asker("bot:100001", ToolScope(None, lambda _query: PLACES, dict(OWNER_STAFF)))
        self.shop_asker = Asker("bot:100002", ToolScope(SHOP, lambda _query: []))

    async def switch(self, enabled: bool) -> None:
        async with self.Session() as session:
            await assistant_settings.set_enabled(session, enabled)

    async def connect(self, *, role: str = "main", key: str = API_KEY, shop_id: int | None = None, **values: object) -> int:
        """Switch the assistant on with one tested Claude model."""
        async with self.Session() as session:
            await set_setting(session, assistant_settings.ENABLED_KEY, "1")
            model = AssistantModel(**{
                "shop_id": shop_id, "provider": "claude", "base_url": "https://api.anthropic.com/v1", "model_name": "m-1",
                "api_key_encrypted": encrypt_secret(key), "role": role, "tools_ok": True, **values,
            })
            session.add(model)
            await session.commit()
            return int(model.id)
