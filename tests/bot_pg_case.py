"""The real bot in a simulated chat with a fake PasarGuard: as the platform owner, or as a representative."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy import select

from app.db.models import ResellerProfile, ShopStaffAction
from app.services.org_principals import bind_reseller_profile_principal, ensure_owner_principal
from app.services.pg_access import map_pg_role_to_features
from tests.chat_sim import ChatSim
from tests.pg_platform_account import OWNER_ROLE, capabilities_of
from tests.pg_role_panel import GB, RoleAdminPanel

DAY_START = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0).isoformat()
NODE = {"id": 3, "name": "DE", "address": "192.0.2.1", "port": 62050, "api_port": 62051, "connection_type": "grpc",
        "core_config_id": 2, "keep_alive": 60, "usage_coefficient": 1.0, "data_limit": 0,
        "data_limit_reset_strategy": "no_reset", "api_key": "stored-node-key", "server_ca": "ca", "status": "connected"}
HOST = {"id": 5, "remark": "DE", "address": ["a.example"], "port": 443, "inbound_tag": "vless", "priority": 1,
        "security": "tls", "sni": ["s.example"], "future_field": {"a": 1}}
TEMPLATE = {"id": 4, "name": "ماهانه", "data_limit": 30 * GB, "expire_duration": 30 * 86_400, "group_ids": [1, 77],
            "status": "active", "data_limit_reset_strategy": "no_reset", "is_disabled": False}
DEVICE = {"id": 11, "hwid": "abc/def?0123456789", "device_model": "<b>Pixel", "device_os": "Android"}


class BotPanel(RoleAdminPanel):
    """Users 7 (of ``root``), 8 (of ``ali``) and 9 (of the shop's admin), and one of every other object."""

    def __init__(self, account_role: dict[str, Any] | None = None, username: str = "root") -> None:
        super().__init__(account_role)
        self.username = username
        self.silent: set[str] = set()
        self.version = "5.6.0"
        self.owners = {7: "root", 8: "ali", 9: "shopadmin"}
        self.devices = [dict(DEVICE)]

    def _asked(self, name: str) -> None:
        if name in self.silent:
            raise httpx.ReadTimeout("10.0.0.1 did not answer")

    def _write(self, *call: Any) -> dict[str, Any]:
        self.writes.append(call)
        self._asked(call[0])
        return {}

    async def get_current_admin(self) -> dict[str, Any]:
        return {"id": 1, "username": self.username, "role": self.account_role}

    async def get_user_by_id(self, user_id: int, **_kwargs: Any) -> dict[str, Any] | None:
        owner = self.owners.get(user_id)
        return owner and {"id": user_id, "username": f"u{user_id}", "status": "active", "note": "old note",
                          "hwid_limit": 2, "group_ids": [1], "admin": {"username": owner}}

    async def get_users(self, **params: Any) -> dict[str, Any]:
        self.last_query = params
        users = [await self.get_user_by_id(uid) for uid, owner in self.owners.items() if params.get("admin") in (None, owner)]
        return {"users": users, "total": len(users)}

    async def modify_user_by_id(self, user_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._write("modify_user", user_id, payload)

    async def create_user(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._write("create_user", payload)
        return {"id": 7, "username": payload["username"], "status": "active"}

    async def create_user_from_template(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._write("create_from_template", payload)
        return {"id": 7, "username": payload["username"], "status": "active"}

    async def get_user_templates_simple(self, **_kwargs: Any) -> list[dict[str, Any]]:
        self._asked("get_templates")
        return [{"id": 4, "name": "ماهانه"}, {"id": 8, "name": "سالانه"}]

    async def get_system_stats(self, **_kwargs: Any) -> dict[str, Any]:
        self._asked("get_version")
        return {"version": self.version}

    async def create_node(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._write("create_node", payload)

    async def set_owner_by_id(self, user_id: int, admin: str) -> dict[str, Any]:
        return self._write("set_owner", user_id, admin)

    async def get_user_hwids(self, _user_id: int) -> dict[str, Any]:
        return {"hwids": self.devices}

    async def delete_user_hwid(self, user_id: int, hwid: str) -> dict[str, Any]:
        return self._write("delete_device", user_id, hwid)

    async def reset_user_hwids(self, user_id: int) -> dict[str, Any]:
        return self._write("reset_devices", user_id)

    async def get_node_usage(self, _target: int | str, **_query: Any) -> dict[str, Any]:
        self._asked("get_usage")
        return {"stats": {"-1": [{"period_start": DAY_START, "total_traffic": 3 * GB}]}}

    get_admin_usage = get_node_usage

    async def get_nodes(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [dict(NODE)]

    async def get_node(self, node_id: int) -> dict[str, Any]:
        return {**NODE, "id": node_id}

    async def get_cores_simple(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": 2, "name": "main"}, {"id": 6, "name": "second"}]

    get_cores = get_cores_simple

    async def modify_node(self, node_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._write("modify_node", node_id, payload)

    async def get_inbounds(self) -> list[str]:
        return ["vless", "trojan"]

    async def get_hosts(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [dict(HOST)]

    async def get_host(self, host_id: int) -> dict[str, Any]:
        return {**HOST, "id": host_id}

    async def modify_host(self, host_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._write("modify_host", host_id, payload)

    async def create_host(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._write("create_host", payload)

    async def get_user_template(self, template_id: int) -> dict[str, Any]:
        return {**TEMPLATE, "id": template_id}

    async def modify_user_template(self, template_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._write("modify_template", template_id, payload)

    async def get_group(self, group_id: int) -> dict[str, Any]:
        return {"id": group_id, "name": "یک", "inbound_tags": ["vless"], "is_disabled": False}

    async def create_group(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._write("create_group", payload)

    async def modify_group(self, group_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._write("modify_group", group_id, payload)

    async def get_admins(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": 1, "username": "root", "role": OWNER_ROLE}, await self.get_admin("ali")]

    async def get_admins_simple(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"username": name} for name in ("root", "ali", "vali", "shopadmin")]

    async def get_admin(self, username: str) -> dict[str, Any]:
        return {"id": 2, "username": username, "role": {"id": 5, "name": "نماینده"}, "data_limit": GB, "note": "",
                "status": "active", "used_traffic": 0}

    async def get_admin_roles(self) -> list[dict[str, Any]]:
        return list(self.roles.values())

    async def modify_admin(self, username: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._write("modify_admin", username, payload)

    async def create_admin(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._write("create_admin", payload)

    async def delete_admin(self, username: str) -> dict[str, Any]:
        return self._write("delete_admin", username)

    async def list_users_of_admin(self, username: str, *, limit: int, offset: int) -> dict[str, Any]:
        users = [await self.get_user_by_id(user_id) for user_id, owner in self.owners.items() if owner == username]
        return {"users": users[offset:offset + limit], "total": len(users)}

    async def delete_admin_moving_users(self, username: str, target_id: int) -> None:
        self._write("delete_and_move", username, target_id)

    async def reset_admin_usage(self, username: str) -> dict[str, Any]:
        return self._write("reset_admin", username)


class BotPgCase(unittest.IsolatedAsyncioTestCase):
    chat: ChatSim
    panel: BotPanel

    async def asyncSetUp(self) -> None:
        # A test taps faster than a person.
        self.start("app.bot.middlewares._rate_limited", lambda _telegram_id: False)

    def start(self, target: str, value: Any) -> None:
        patcher = patch(target, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def as_owner(self, role: dict[str, Any] | None = None) -> None:
        """The platform owner; ``role`` is what the panel's own account may do."""
        self.panel = BotPanel(role)
        self.chat = ChatSim(66001)
        await self.chat.start()
        self.addAsyncCleanup(self.chat.stop)
        async with self.chat.Session() as session:
            await ensure_owner_principal(session)
            await session.commit()
        account = {"id": 1, "username": "root", "role": role or OWNER_ROLE}
        self.start("app.services.pasarguard.get_pg", lambda: self.panel)
        self.start("app.services.pg_access.resolve_platform_pg_capabilities",
                   AsyncMock(return_value=capabilities_of(account)))
        await self.chat.type("/start")

    async def as_representative(self, permissions: dict[str, Any]) -> None:
        """A shop's owner in the platform's bot, working with the shop's own panel account."""
        role = {"id": 10, "name": "r10", "is_owner": False, "permissions": permissions,
                "access": {"allowed_template_ids": [4], "allowed_group_ids": [1]}}
        self.panel = BotPanel(role, "shopadmin")
        self.chat = ChatSim(66010, name="Shop")
        await self.chat.start(owner=False)
        self.addAsyncCleanup(self.chat.stop)
        await self.add_shop(telegram_id=66010)
        self.start("app.services.pg_staff_access.resolve_pg_role_id_for_admin", AsyncMock(return_value=10))
        self.start("app.services.pg_access.resolve_reseller_pg_features",
                   AsyncMock(return_value=(map_pg_role_to_features(role), role)))
        self.start("app.services.pasarguard.get_pg", self._never_the_platforms)
        for module in ("pasarguard", "pg_read"):
            self.start(f"app.services.{module}.get_pg_for_reseller", AsyncMock(return_value=self.panel))

    @staticmethod
    def _never_the_platforms() -> None:
        raise AssertionError("a shop must not use the platform's panel account")

    async def add_shop(self, *, telegram_id: int = 66010, bot_token: str | None = None) -> None:
        from app.db.models import BotUser

        async with self.chat.Session() as session:
            await ensure_owner_principal(session)
            user = BotUser(telegram_id=telegram_id, referral_code=f"s{telegram_id}", full_name="Shop", role="reseller")
            session.add(user)
            await session.flush()
            profile = ResellerProfile(
                user_id=user.id, is_active=True, web_username="shop", web_password_hash="x" * 24, bot_token=bot_token,
                setup_completed_at=datetime.now(timezone.utc), pg_admin_username="shopadmin", pg_role_id=10,
            )
            session.add(profile)
            await session.flush()
            await bind_reseller_profile_principal(session, profile)
            await session.commit()

    async def press(self, data: str) -> None:
        """Tap a button carrying ``data``, also one the person was never shown."""
        shown = self.chat.telegram.visible()
        target = next((message for message in reversed(shown) if message.from_bot), None)
        if target is None:
            await self.chat.type("/start")
            target = next(message for message in reversed(self.chat.telegram.visible()) if message.from_bot)
        self.chat.telegram.alerts.clear()
        await self.chat._tap(target, data)

    async def tap(self, *labels: str) -> None:
        for label in labels:
            await self.chat.tap(label)

    async def answer(self, label: str, text: str) -> None:
        """Open a typed field and send its value."""
        await self.tap(label)
        await self.chat.type(text)

    @property
    def text(self) -> str:
        return next(message.text for message in reversed(self.chat.telegram.visible()) if message.from_bot)

    @property
    def data(self) -> list[str]:
        return [data for message in self.chat.telegram.visible() for row in message.inline for _text, data in row]

    @property
    def alerts(self) -> list[str]:
        return self.chat.telegram.alerts

    async def logged(self) -> list[tuple[str, str]]:
        async with self.chat.Session() as session:
            rows = await session.execute(select(ShopStaffAction.action, ShopStaffAction.reason).order_by(ShopStaffAction.id))
            return [(action, reason) for action, reason in rows]
