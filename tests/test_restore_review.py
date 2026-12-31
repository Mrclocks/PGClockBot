"""After a restore nothing sells or runs until the bot and the panel were compared."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select, update
from starlette.testclient import TestClient

from app import config
from app.api.restore_gate_middleware import register_restore_gate
from app.db.models import (
    AccountHold,
    BotUser,
    Order,
    OrgPrincipal,
    Payment,
    PgAdminSubscription,
    Plan,
    ResellerProfile,
    ServiceReservation,
    Setting,
    UserService,
)
from app.services import restore_decisions
from app.services.billing import GB
from app.services.job_metrics import tracked_job
from app.services.pasarguard import PasarGuardError
from app.services.plan_links import remember_names
from app.services.restore_carry import carry_facts
from app.services.restore_facts import read_facts
from app.services.restore_review import (
    REVIEW_PATH,
    drop_review,
    read_review,
    review_waiting,
    save_review,
    start_review,
    undo_review,
)
from app.services.secret_box import decrypt_secret
from tests.postgres_support import PostgresTestCase
from tests.representative_family import PASSWORD, add_member

NOW = datetime.now(timezone.utc)


class FakePanel:
    """Admins and users of a panel, with PasarGuard's rule for the usage of a changed owner."""

    def __init__(self) -> None:
        self.admins: dict[str, dict] = {}
        self.users: dict[int, dict] = {}
        self.groups: dict[int, str] = {}
        self.is_down = False
        self.fail_owner_once = False

    def add_admin(self, name: str, *, gb: int = 0, status: str = "active") -> None:
        self.admins[name] = {"username": name, "data_limit": gb * GB, "used_traffic": 0, "status": status, "role": None}

    def add_user(self, user_id: int, name: str, *, owner: str | None, used_gb: int = 0, gb: int = 20, status: str = "active") -> None:
        self.users[user_id] = {
            "id": user_id, "username": name, "admin": owner, "used_traffic": used_gb * GB, "data_limit": gb * GB,
            "expire": None, "status": status,
        }

    def _answer(self) -> None:
        if self.is_down:
            raise PasarGuardError("down", 502)

    async def get_admins(self):
        self._answer()
        return list(self.admins.values())

    async def get_admin(self, name):
        self._answer()
        return self.admins.get(name)

    async def get_admin_gate(self, name):
        if self.is_down:
            return "unreachable", None
        return ("ok", self.admins[name]) if name in self.admins else ("missing", None)

    async def get_admin_roles(self):
        return []

    async def get_admin_roles_with_limits(self):
        return []

    async def get_current_admin(self):
        return {"username": "root", "role": {"is_owner": True}}

    async def create_admin(self, payload):
        assert payload["username"] not in self.admins
        self.add_admin(payload["username"])
        self.admins[payload["username"]].update(payload)

    async def modify_admin(self, name, payload):
        self.admins[name].update(payload)

    async def list_users_by_ids(self, ids):
        self._answer()
        return {"users": [self.users[i] for i in ids if i in self.users]}

    async def get_groups_simple(self):
        self._answer()
        return [{"id": group_id, "name": name} for group_id, name in self.groups.items()]

    async def get_user_templates_simple(self):
        self._answer()
        return []

    async def get_user_by_id(self, user_id):
        self._answer()
        if user_id not in self.users:
            raise PasarGuardError("not found", 404)
        return self.users[user_id]

    async def set_owner_in_bulk(self, ids, name):
        if self.fail_owner_once:
            self.fail_owner_once = False
            raise PasarGuardError("timeout", None)
        if any(i not in self.users for i in ids):
            raise PasarGuardError("not found", 404)
        for user_id in ids:
            await self.set_owner_by_id(user_id, name)

    async def set_owner_by_id(self, user_id, name):
        user = self.users[user_id]
        if user["admin"] not in (None, name):
            self.admins[name]["used_traffic"] += user["used_traffic"]
        user["admin"] = name


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    return tmp_path


class ReviewCase(PostgresTestCase):
    @pytest.fixture(autouse=True)
    def _data(self, data_dir):
        self.data_dir = data_dir

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = FakePanel()
        async with self.Session() as session:
            self.shop = await add_member(session, "Shop_One", gb=100, users=10)
            self.other = await add_member(session, "Shop_Two", gb=100, users=10)
            await session.execute(update(PgAdminSubscription).values(
                access_status="active", expires_at=NOW + timedelta(days=5), started_at=NOW - timedelta(days=25)))
            await session.execute(update(BotUser).values(wallet_balance=500))
            await session.commit()
        self.panel.add_admin("Shop_One", gb=100)
        self.panel.add_admin("Shop_Two", gb=100)

    async def facts(self) -> dict:
        async with self.Session() as session:
            return await session.run_sync(lambda s: read_facts(s.connection(), now=datetime.now(timezone.utc)))

    async def sub(self, name: str = "Shop_One") -> PgAdminSubscription:
        async with self.Session() as session:
            return await session.scalar(select(PgAdminSubscription).where(PgAdminSubscription.pg_username == name))

    async def set_sub(self, name: str = "Shop_One", **values) -> None:
        async with self.Session() as session:
            await session.execute(update(PgAdminSubscription).where(PgAdminSubscription.pg_username == name).values(**values))
            await session.commit()

    async def add_service(self, user_id: int, name: str, *, shop_id: int | None = None, **values) -> int:
        async with self.Session() as session:
            customer = BotUser(telegram_id=9000 + user_id, role="user", referral_code=f"c{user_id}")
            session.add(customer)
            await session.flush()
            service = UserService(bot_user_id=customer.id, pg_user_id=user_id, pg_username=name, shop_id=shop_id or self.shop.shop_id, **values)
            session.add(service)
            await session.commit()
            return service.id

    async def review(self) -> bool:
        async with self.Session() as session:
            return await restore_decisions.run_review(session, self.panel)

    async def decide(self, key: str, choice: str) -> bool:
        async with self.Session() as session:
            return await restore_decisions.decide(session, self.panel, key, choice)


class ReviewTests(ReviewCase):
    async def test_a_restore_that_matches_the_panel_opens_by_itself(self):
        start_review(await self.facts(), restore_id="r", data_dir=self.data_dir)
        assert await self.review() is True
        assert not review_waiting()

    async def test_a_silent_panel_keeps_everything_held(self):
        self.panel.is_down = True
        start_review(None, restore_id="r", data_dir=self.data_dir)
        assert await self.review() is False
        assert read_review()["panel_down"] is True
        self.panel.is_down = False
        assert await self.review() is True

    async def test_a_period_renewed_after_the_backup_is_kept_and_wallets_are_not_touched(self):
        await self.set_sub(renew_generation=3, expires_at=NOW + timedelta(days=30), base_gb=350)
        facts = await self.facts()
        # The backup: the old period, already over.
        await self.set_sub(renew_generation=2, expires_at=NOW - timedelta(days=1), base_gb=100)
        start_review(facts, restore_id="r", data_dir=self.data_dir)
        assert await self.review() is True
        sub = await self.sub()
        assert (sub.renew_generation, sub.base_gb, sub.access_status) == (3, 350, "active")
        assert sub.expires_at > NOW
        async with self.Session() as session:
            assert set(await session.scalars(select(BotUser.wallet_balance))) == {500}

    async def test_an_older_live_period_never_replaces_the_restored_one(self):
        facts = await self.facts()
        await self.set_sub(renew_generation=5, base_gb=700)
        async with self.Session() as session:
            assert (await carry_facts(session, facts)).periods == 0
        assert (await self.sub()).base_gb == 700

    async def test_a_same_named_row_of_another_time_is_not_the_same_representative(self):
        await self.set_sub(renew_generation=9)
        facts = await self.facts()
        await self.set_sub(renew_generation=1, created_at=NOW - timedelta(days=400))
        async with self.Session() as session:
            assert (await carry_facts(session, facts)).periods == 0

    async def test_without_facts_an_ended_period_that_still_runs_is_the_owners_choice(self):
        await self.set_sub(expires_at=NOW - timedelta(days=1))
        start_review(None, restore_id="r", data_dir=self.data_dir)
        assert await self.review() is False
        assert [q["key"] for q in read_review()["questions"]] == ["ended:Shop_One"]
        with patch("app.services.pasarguard.get_pg", return_value=self.panel), patch(
            "app.services.billing_suspend._set_admin_enabled", AsyncMock(return_value=True)
        ):
            assert await self.decide("ended:Shop_One", "grace") is True
        sub = await self.sub()
        assert sub.access_status == "active"
        assert NOW + timedelta(days=2) < sub.expires_at < NOW + timedelta(days=4)
        assert not review_waiting()

    async def test_cutting_a_recorded_end_sends_it_through_the_same_job_again(self):
        await self.set_sub(access_status="expired", expired_at=NOW - timedelta(days=1), expires_at=NOW - timedelta(days=1))
        start_review(None, restore_id="r", data_dir=self.data_dir)
        assert await self.review() is False
        assert await self.decide("ended:Shop_One", "cut") is True
        assert (await self.sub()).access_pending is True

    async def test_unknown_choices_and_answered_questions_change_nothing(self):
        await self.set_sub(expires_at=NOW - timedelta(days=1))
        start_review(None, restore_id="r", data_dir=self.data_dir)
        await self.review()
        for key, choice in (("ended:Shop_One", "rebuild"), ("missing:Shop_One", "rebuild"), ("", "")):
            with pytest.raises(ValueError):
                await self.decide(key, choice)
        assert review_waiting()

    async def test_the_owner_may_start_work_and_still_keeps_the_newer_periods(self):
        await self.set_sub(renew_generation=3, base_gb=350)
        facts = await self.facts()
        await self.set_sub(renew_generation=2, base_gb=100)
        self.panel.is_down = True
        start_review(facts, restore_id="r", data_dir=self.data_dir)
        async with self.Session() as session:
            await restore_decisions.end_review(session)
        assert not review_waiting()
        assert (await self.sub()).base_gb == 350


class FinishedWorkTests(ReviewCase):
    async def _reservation(self, status: str = "done") -> tuple[int, int]:
        service_id = await self.add_service(71, "cust71", quota_synced_at=NOW, quota_data_limit_bytes=20 * GB)
        async with self.Session() as session:
            user_id = await session.scalar(select(UserService.bot_user_id).where(UserService.id == service_id))
            row = ServiceReservation(service_id=service_id, user_id=user_id, shop_id=self.shop.shop_id, plan_name="p", amount=10, terms="{}", status=status)
            order = Order(user_id=user_id, amount=10, status="delivered", service_id=service_id, reseller_id=self.shop.shop_id)
            session.add_all([row, order])
            await session.flush()
            session.add(Payment(order_id=order.id, user_id=user_id, amount=10, method="card", status="approved"))
            await session.commit()
            return row.id, order.id

    async def _reopen(self, row_id: int, order_id: int) -> None:
        async with self.Session() as session:
            await session.execute(update(ServiceReservation).values(status="reserved"))
            await session.execute(update(Order).values(status="awaiting_approval", delivered_at=None))
            await session.execute(update(Payment).values(status="pending"))
            await session.commit()

    async def _states(self) -> tuple[str, str, str]:
        async with self.Session() as session:
            return (
                await session.scalar(select(ServiceReservation.status)), await session.scalar(select(Order.status)),
                await session.scalar(select(Payment.status)),
            )

    async def test_work_the_panel_already_has_is_not_done_again(self):
        ids = await self._reservation()
        facts = await self.facts()
        await self._reopen(*ids)
        async with self.Session() as session:
            assert (await carry_facts(session, facts)).finished == 2
        assert await self._states() == ("done", "delivered", "approved")
        async with self.Session() as session:
            assert (await carry_facts(session, facts)).finished == 0

    async def test_a_refused_receipt_stays_open_because_its_refund_is_not_in_the_backup(self):
        ids = await self._reservation()
        async with self.Session() as session:
            await session.execute(update(Order).values(status="cancelled"))
            await session.commit()
        facts = await self.facts()
        await self._reopen(*ids)
        async with self.Session() as session:
            await carry_facts(session, facts)
        assert (await self._states())[1] == "awaiting_approval"

    async def test_without_facts_open_work_with_a_changed_panel_user_is_asked(self):
        await self._reopen(*await self._reservation())
        self.panel.add_user(71, "cust71", owner="Shop_One", gb=60)
        start_review(None, restore_id="r", data_dir=self.data_dir)
        assert await self.review() is False
        question = read_review()["questions"][0]
        assert (question["kind"], question["shown"], len(question["rows"])) == ("work", "cust71", 2)
        assert await self.decide("work:", "done") is True
        assert await self._states() == ("done", "delivered", "approved")

    async def test_open_work_the_panel_has_not_seen_is_not_a_question(self):
        await self._reopen(*await self._reservation())
        self.panel.add_user(71, "cust71", owner="Shop_One", gb=20)
        start_review(None, restore_id="r", data_dir=self.data_dir)
        assert await self.review() is True
        assert (await self._states())[0] == "reserved"


class RebuildCase(ReviewCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        for user_id, used in ((11, 18), (12, 12)):
            await self.add_service(user_id, f"cust{user_id}")
            self.panel.add_user(user_id, f"cust{user_id}", owner=None, used_gb=used)
        await self.add_service(21, "cust21", shop_id=self.other.shop_id)
        self.panel.add_user(21, "cust21", owner="Shop_Two")
        del self.panel.admins["Shop_One"]
        start_review(None, restore_id="r", data_dir=self.data_dir)


class RebuildTests(RebuildCase):
    async def test_the_representative_comes_back_with_its_customers_and_used_volume(self):
        assert await self.review() is False
        assert read_review()["questions"][0]["services"] == 2
        assert await self.decide("missing:Shop_One", "rebuild") is True
        admin = self.panel.admins["Shop_One"]
        assert admin["password"] == PASSWORD
        assert admin["data_limit"] == (100 - 30) * GB
        assert {u["id"]: u["admin"] for u in self.panel.users.values()} == {11: "Shop_One", 12: "Shop_One", 21: "Shop_Two"}

    async def test_usage_the_panel_counts_itself_is_not_taken_off_twice(self):
        self.panel.users[11]["admin"] = self.panel.users[12]["admin"] = "root"
        await self.review()
        await self.decide("missing:Shop_One", "rebuild")
        admin = self.panel.admins["Shop_One"]
        assert (admin["used_traffic"], admin["data_limit"]) == (30 * GB, 100 * GB)

    async def test_a_rebuild_cut_off_half_way_is_still_asked_and_finishes(self):
        await self.review()
        self.panel.fail_owner_once = True
        with pytest.raises(PasarGuardError):
            await self.decide("missing:Shop_One", "rebuild")
        assert "Shop_One" in self.panel.admins
        assert await self.review() is False
        assert await self.decide("missing:Shop_One", "rebuild") is True
        assert self.panel.users[11]["admin"] == "Shop_One"
        assert self.panel.admins["Shop_One"]["data_limit"] == 70 * GB

    async def test_a_customer_gone_from_the_panel_or_replaced_by_a_namesake_id_is_left_alone(self):
        del self.panel.users[11]
        self.panel.users[12]["username"] = "somebody_else"
        await self.review()
        await self.decide("missing:Shop_One", "rebuild")
        assert self.panel.users[12]["admin"] is None

    async def test_an_unreadable_password_is_replaced_and_stored(self):
        async with self.Session() as session:
            await session.execute(update(OrgPrincipal).values(pg_password_enc=None))
            await session.execute(update(ResellerProfile).values(pg_api_key_enc="old"))
            await session.commit()
        await self.review()
        await self.decide("missing:Shop_One", "rebuild")
        async with self.Session() as session:
            profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.pg_admin_username == "Shop_One"))
        assert decrypt_secret(profile.pg_admin_password_enc) == self.panel.admins["Shop_One"]["password"]
        assert profile.pg_api_key_enc is None


class RebuildOfStoppedShopTests(RebuildCase):
    """A shop that was off in the backup must not come back selling."""

    async def _rebuild(self) -> dict:
        assert await self.review() is False
        assert await self.decide("missing:Shop_One", "rebuild") is True
        return self.panel.admins["Shop_One"]

    async def test_an_ended_period_stays_ended(self):
        await self.set_sub(access_status="expired", expired_at=NOW - timedelta(days=1), expires_at=NOW - timedelta(days=1))
        assert (await self._rebuild())["status"] == "disabled"
        assert (await self.sub()).access_pending is True

    async def test_a_shop_without_balance_stays_suspended(self):
        async with self.Session() as session:
            await session.execute(update(ResellerProfile).where(ResellerProfile.pg_admin_username == "Shop_One")
                                  .values(billing_suspended_at=NOW, billing_access_pending=False))
            await session.commit()
        assert (await self._rebuild())["status"] == "disabled"
        async with self.Session() as session:
            pending = await session.scalar(select(ResellerProfile.billing_access_pending)
                                           .where(ResellerProfile.pg_admin_username == "Shop_One"))
        assert pending is True

    async def test_a_shop_the_owner_closed_stays_closed(self):
        async with self.Session() as session:
            session.add(AccountHold(kind="shop", target_user_id=self.shop.shop_id, scope_shop_id=self.shop.shop_id, pg_admin_username="Shop_One",
                                    status="held", admin_state="skipped"))
            await session.commit()
        assert (await self._rebuild())["status"] == "disabled"

    async def test_a_running_shop_comes_back_running(self):
        assert (await self._rebuild())["status"] == "active"


class OtherPanelTests(ReviewCase):
    """The backup was restored on a bot that talks to an empty or another PasarGuard."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        for user_id in range(1, 6):
            await self.add_service(user_id, f"cust{user_id}")

    def fill_panel(self) -> None:
        for user_id in range(1, 6):
            self.panel.add_user(user_id, f"cust{user_id}", owner="Shop_One")

    async def test_an_empty_panel_keeps_sales_held_and_is_the_only_question(self):
        self.panel.admins.clear()
        start_review(await self.facts(), restore_id="r", data_dir=self.data_dir)
        assert not await self.review()
        questions = read_review()["questions"]
        assert [(q["key"], q["services"], q["found"]) for q in questions] == [("panel:", 5, 0)]
        assert review_waiting()

    async def test_without_representatives_the_review_does_not_open_by_itself(self):
        async with self.Session() as session:
            await session.execute(update(ResellerProfile).values(pg_admin_username=None))
            await session.commit()
        start_review(await self.facts(), restore_id="r", data_dir=self.data_dir)
        assert not await self.review()
        assert review_waiting()

    async def test_the_review_ends_by_itself_once_the_right_panel_is_back(self):
        start_review(await self.facts(), restore_id="r", data_dir=self.data_dir)
        assert not await self.review()
        self.fill_panel()
        assert await self.review()
        assert not review_waiting()

    async def test_accepting_the_panel_asks_what_it_lacks_before_sales_start(self):
        del self.panel.admins["Shop_One"]
        start_review(await self.facts(), restore_id="r", data_dir=self.data_dir)
        await self.review()
        assert not await self.decide("panel:", "accept")
        assert [q["key"] for q in read_review()["questions"]] == ["missing:Shop_One"]
        assert await self.decide("missing:Shop_One", "keep")
        assert not review_waiting()

    async def test_accepting_the_panel_with_nothing_else_open_starts_sales(self):
        start_review(await self.facts(), restore_id="r", data_dir=self.data_dir)
        await self.review()
        assert await self.decide("panel:", "accept")
        assert not review_waiting()

    async def test_a_panel_that_goes_silent_after_the_answer_keeps_sales_held(self):
        start_review(await self.facts(), restore_id="r", data_dir=self.data_dir)
        await self.review()
        self.panel.is_down = True
        assert not await self.decide("panel:", "accept")
        assert read_review()["panel_down"] and review_waiting()


class PlanLinkReviewTests(ReviewCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            session.add(Plan(name="VIP", price=1000, duration_days=30, data_limit_gb=10, pg_group_ids="1", is_active=True))
            await session.commit()
        self.panel.groups = {1: "vip"}
        async with self.Session() as session:
            await remember_names(session, self.panel)

    async def plan(self) -> tuple[str, bool]:
        async with self.Session() as session:
            return (await session.execute(select(Plan.pg_group_ids, Plan.is_active))).one()

    async def test_a_plan_whose_group_is_gone_holds_sales_until_the_owner_answers(self):
        self.panel.groups = {2: "other"}
        start_review(await self.facts(), restore_id="r", data_dir=self.data_dir)
        assert not await self.review()
        assert [(q["key"], q["fixable"]) for q in read_review()["questions"]] == [("plans:", 0)]
        assert await self.decide("plans:", "off")
        assert await self.plan() == ("1", False)
        assert not review_waiting()

    async def test_a_renamed_group_of_the_same_panel_is_no_question(self):
        await self.add_service(1, "cust1")
        self.panel.add_user(1, "cust1", owner="Shop_One")
        self.panel.groups = {1: "vip new"}
        start_review(await self.facts(), restore_id="r", data_dir=self.data_dir)
        assert await self.review()

    async def test_without_a_service_to_compare_a_group_id_with_another_name_is_asked_about(self):
        self.panel.groups = {1: "free", 7: "vip"}
        start_review(await self.facts(), restore_id="r", data_dir=self.data_dir)
        assert not await self.review()
        assert [(q["key"], q["fixable"]) for q in read_review()["questions"]] == [("plans:", 1)]

    async def test_a_backup_without_names_does_not_call_working_plans_broken(self):
        async with self.Session() as session:
            await session.execute(delete(Setting))
            await session.commit()
        start_review(await self.facts(), restore_id="r", data_dir=self.data_dir)
        assert await self.review()

    async def test_on_an_accepted_panel_the_same_id_of_another_group_is_linked_by_name(self):
        await self.add_service(1, "cust1")
        self.panel.groups = {1: "free", 7: "vip"}
        start_review(await self.facts(), restore_id="r", data_dir=self.data_dir)
        await self.review()
        assert not await self.decide("panel:", "accept")
        assert [q["key"] for q in read_review()["questions"]] == ["plans:"]
        assert await self.decide("plans:", "relink")
        assert await self.plan() == ("7", True)


def test_a_second_restore_never_takes_restored_data_for_the_live_one(data_dir):
    """The live data was unreadable before the first restore; what the second one replaces is only that backup."""
    start_review(None, restore_id="first", data_dir=data_dir)
    start_review({"periods": {"a": {}}}, restore_id="second", data_dir=data_dir)
    assert read_review()["facts"] is None


def test_a_rolled_back_restore_brings_the_open_review_before_it_back(data_dir):
    start_review({"periods": {"a": {}}}, restore_id="first", data_dir=data_dir)
    start_review({"periods": {}}, restore_id="second", data_dir=data_dir)
    assert read_review()["facts"] == {"periods": {"a": {}}}
    undo_review("other", data_dir=data_dir)
    assert read_review()["restore_id"] == "second"
    undo_review("second", data_dir=data_dir)
    assert read_review()["restore_id"] == "first"
    undo_review("first", data_dir=data_dir)
    assert not review_waiting()


def test_jobs_wait_for_the_review_but_backups_go_on(data_dir):
    start_review(None, restore_id="r", data_dir=data_dir)
    ran = []

    async def job(name):
        ran.append(name)

    def run(name):
        asyncio.run(tracked_job(name, job)(name))

    for name in ("reseller_billing", "scheduled_backup", "restore_review"):
        run(name)
    assert ran == ["scheduled_backup", "restore_review"]
    drop_review()
    run("reseller_billing")
    assert ran[-1] == "reseller_billing"


def _web() -> TestClient:
    app = FastAPI()
    register_restore_gate(app)

    @app.api_route("/{path:path}", methods=["GET", "POST"])
    async def anything(path: str):
        return {"path": path}

    return TestClient(app, follow_redirects=False)


def test_staff_are_led_to_the_review_and_customers_and_payments_wait(data_dir):
    save_review({})
    client = _web()
    staff = {"cookie": "session=x"}
    assert client.get("/users", headers=staff).headers["location"] == REVIEW_PATH
    assert client.get("/").headers["location"] == REVIEW_PATH
    for path in (REVIEW_PATH, "/login", "/settings", "/setup/restore", "/static/app.css", "/health"):
        assert client.get(path, headers=staff).status_code == 200, path
    assert client.get("/inbox", headers={**staff, "sec-fetch-mode": "cors"}).status_code == 503
    assert client.get("/miniapp").status_code == 503
    assert client.get("/payments/settlement/psp/1", headers=staff).status_code == 503
    assert client.post("/payments/settlement/psp").status_code == 503
    assert client.post("/users/1/delete", headers=staff).status_code == 503
    assert client.get("/settingsx", headers=staff).status_code == 303
    drop_review()
    assert client.get("/users", headers=staff).status_code == 200


def test_the_bot_tells_customers_to_wait_and_the_owner_where_to_go(data_dir):
    from app.bot import restore_gate as gate

    save_review({})

    def update_of(sender: int) -> SimpleNamespace:
        return SimpleNamespace(callback_query=None, message=SimpleNamespace(from_user=SimpleNamespace(id=sender)))

    with patch.object(gate, "get_settings", return_value=SimpleNamespace(admin_ids=[1])):
        assert gate._notice(update_of(1)) == gate.OWNER_REVIEW_MESSAGE
        assert gate._notice(update_of(2)) == gate.REVIEW_MESSAGE
        drop_review()
        assert gate._notice(update_of(2)) is None
