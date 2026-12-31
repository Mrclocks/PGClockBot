"""Whether the connected PasarGuard is the panel the bot's services live on."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.db.models import BotUser, UserService
from app.services.panel_match import PanelMatch, PanelUnreadable, match_panel
from app.services.pasarguard import PasarGuardError
from tests.postgres_support import PostgresTestCase, add_shop_users

NOW = datetime.now(timezone.utc)
SHOP = 77


class FakePanel:
    def __init__(self, users: dict[int, str], *, is_owner: bool = True) -> None:
        self.users = users
        self.is_owner = is_owner
        self.is_filter_ignored = False
        self.error: Exception | None = None
        self.single_reads = 0

    async def get_current_admin(self) -> dict:
        if self.error is not None:
            raise self.error
        return {"username": "root", "role": {"id": 1, "is_owner": self.is_owner}}

    async def list_users_by_ids(self, ids: list[int]) -> dict:
        shown = [999_999] if self.is_filter_ignored else [i for i in ids if i in self.users]
        return {"users": [{"id": i, "username": self.users.get(i, "someone")} for i in shown]}

    async def get_user_by_id(self, user_id: int) -> dict:
        self.single_reads += 1
        if user_id not in self.users:
            raise PasarGuardError("not found", 404)
        return {"id": user_id, "username": self.users[user_id]}


class PanelMatchTests(PostgresTestCase):
    async def add(self, count: int, *, start: int = 1, shop_id: int | None = None, **values) -> None:
        if shop_id is not None:
            await add_shop_users(self.Session, shop_id)
        async with self.Session() as session:
            for number in range(start, start + count):
                customer = BotUser(telegram_id=5000 + number, role="user", referral_code=f"m{number}")
                session.add(customer)
                await session.flush()
                session.add(UserService(
                    bot_user_id=customer.id, pg_user_id=number, pg_username=f"Cust{number}", shop_id=shop_id, **values,
                ))
            await session.commit()

    async def match(self, panel: FakePanel) -> PanelMatch:
        async with self.Session() as session:
            return await match_panel(session, panel)

    async def test_the_right_panel_is_known_whatever_the_case_of_the_names(self) -> None:
        await self.add(4)
        panel = FakePanel({n: f"cust{n}" for n in range(1, 5)})
        assert await self.match(panel) == PanelMatch(checked=4, found=4)
        assert panel.single_reads == 0

    async def test_an_empty_panel_is_another_panel(self) -> None:
        await self.add(4)
        match = await self.match(FakePanel({}))
        assert match == PanelMatch(checked=4, found=0) and match.is_other_panel

    async def test_ids_that_belong_to_other_names_are_not_known(self) -> None:
        await self.add(4)
        assert (await self.match(FakePanel({n: f"new{n}" for n in range(1, 5)}))).is_other_panel

    async def test_services_removed_one_by_one_do_not_make_it_another_panel(self) -> None:
        await self.add(5)
        assert not (await self.match(FakePanel({3: "Cust3"}))).is_other_panel

    async def test_a_panel_from_an_older_backup_is_still_the_same_panel(self) -> None:
        await self.add(130)
        match = await self.match(FakePanel({n: f"Cust{n}" for n in range(1, 31)}))
        assert match == PanelMatch(checked=100, found=30) and not match.is_other_panel

    async def test_a_large_shop_on_an_empty_panel_costs_few_calls(self) -> None:
        await self.add(130)
        panel = FakePanel({})
        assert (await self.match(panel)).is_other_panel
        assert panel.single_reads <= 20

    async def test_a_list_that_ignores_the_ids_is_not_believed(self) -> None:
        await self.add(4)
        panel = FakePanel({n: f"Cust{n}" for n in range(1, 5)})
        panel.is_filter_ignored = True
        assert not (await self.match(panel)).is_other_panel

    async def test_services_that_may_be_gone_for_a_reason_are_not_compared(self) -> None:
        await self.add(1, start=1, quota_expire_at=NOW - timedelta(days=1))
        await self.add(1, start=2, volume_exhausted_at=NOW)
        await self.add(1, start=3, panel_missing_at=NOW)
        await self.add(1, start=4, is_cancelled=True)
        match = await self.match(FakePanel({}))
        assert match == PanelMatch(checked=0, found=0) and not match.is_other_panel

    async def test_an_admin_that_sees_only_its_own_users_is_not_asked_about_shops(self) -> None:
        await self.add(3, shop_id=SHOP)
        assert (await self.match(FakePanel({}, is_owner=False))).checked == 0
        assert (await self.match(FakePanel({}))).is_other_panel

    async def test_a_panel_that_does_not_describe_its_admin_is_still_compared(self) -> None:
        await self.add(3)
        await self.add(2, start=10, shop_id=SHOP)
        panel = FakePanel({})
        panel.error = PasarGuardError("not found", 404)
        match = await self.match(panel)
        assert match == PanelMatch(checked=3, found=0) and match.is_other_panel

    async def test_a_silent_panel_says_nothing(self) -> None:
        await self.add(2)
        panel = FakePanel({})
        for error in (httpx.ConnectError("x"), PasarGuardError("down", 502), TimeoutError()):
            panel.error = error
            with pytest.raises(PanelUnreadable):
                await self.match(panel)

    async def test_users_the_panel_will_not_tell_about_prove_nothing(self) -> None:
        await self.add(2)
        panel = FakePanel({})

        async def refuse(_user_id: int) -> dict:
            raise PasarGuardError("forbidden", 403)

        panel.get_user_by_id = refuse
        assert not (await self.match(panel)).is_other_panel
