"""«سرویس‌های من»: each service shows its state, ended ones are red and listed last."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot import keyboards as kb
from app.bot.nav_inline import service_card_keyboard, services_list_keyboard
from app.db import Base
from app.db.models import BotUser, ServiceFreeze, UserService
from app.services.service_freeze import frozen_service_ids
from app.services.service_list_status import (
    ServiceListState,
    is_service_ended,
    load_service_list,
    order_for_service_list,
    service_list_state,
)
from tests.postgres_support import scoped_async_engine

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
SHOP_ID = 5
CUSTOMER_ID = 7
OTHER_CUSTOMER_ID = 8
OTHER_SHOP_ID = 6


def _service(
    sid: int,
    *,
    status: str | None = "active",
    expire_in: timedelta | None = None,
    synced: bool = True,
    cancelled: bool = False,
    cancelling: bool = False,
    base: datetime = NOW,
) -> UserService:
    return UserService(
        id=sid,
        bot_user_id=CUSTOMER_ID,
        pg_username=f"svc{sid}",
        quota_status=status,
        quota_expire_at=base + expire_in if expire_in is not None else None,
        quota_synced_at=base if synced else None,
        is_cancelled=cancelled,
        cancellation_pending=cancelling,
    )


def _state(service: UserService, frozen_ids: frozenset[int] = frozenset()) -> ServiceListState:
    return service_list_state(service, now=NOW, frozen_ids=frozen_ids)


def _buttons(markup) -> list:
    return [button for row in markup.inline_keyboard for button in row]


class ServiceListStateTests(unittest.TestCase):
    def test_panel_statuses_map_to_their_own_state(self) -> None:
        self.assertIs(_state(_service(1, status="expired")), ServiceListState.EXPIRED)
        self.assertIs(_state(_service(1, status="limited")), ServiceListState.VOLUME_FINISHED)
        self.assertIs(_state(_service(1, status="disabled")), ServiceListState.DISABLED)
        self.assertIs(_state(_service(1, status="on_hold")), ServiceListState.ON_HOLD)
        self.assertIs(_state(_service(1, status="ACTIVE ")), ServiceListState.ACTIVE)

    def test_a_passed_expiry_counts_as_expired_while_the_cached_status_lags(self) -> None:
        self.assertIs(_state(_service(1, expire_in=timedelta(minutes=-1))), ServiceListState.EXPIRED)

    def test_three_days_or_less_left_is_expiring(self) -> None:
        self.assertIs(_state(_service(1, expire_in=timedelta(days=3))), ServiceListState.EXPIRING)
        self.assertIs(_state(_service(1, expire_in=timedelta(days=3, seconds=1))), ServiceListState.ACTIVE)

    def test_an_expiry_from_a_never_synced_cache_is_ignored(self) -> None:
        self.assertIs(_state(_service(1, expire_in=timedelta(days=-5), synced=False)), ServiceListState.ACTIVE)

    def test_unknown_status_and_unlimited_time_stay_active(self) -> None:
        self.assertIs(_state(_service(1, status=None)), ServiceListState.ACTIVE)

    def test_the_customers_own_pause_and_cancellation_outrank_the_panel_status(self) -> None:
        self.assertIs(_state(_service(1, status="expired", cancelled=True)), ServiceListState.CANCELLED)
        self.assertIs(_state(_service(1, status="active", cancelling=True)), ServiceListState.CANCELLING)
        self.assertIs(_state(_service(1, status="disabled"), frozenset({1})), ServiceListState.FROZEN)

    def test_ended_services_go_last_and_newest_comes_first_in_each_group(self) -> None:
        services = [
            _service(1),
            _service(2, status="expired"),
            _service(3, status="on_hold"),
            _service(4, status="limited"),
            _service(5, status="disabled"),
        ]
        ordered = order_for_service_list(services, now=NOW, frozen_ids=frozenset({5}))
        self.assertEqual([int(s.id) for s in ordered], [5, 3, 1, 4, 2])


def _live(sid: int, **kwargs) -> UserService:
    """A service dated from the real clock: the list keyboard reads ``datetime.now``, not ``NOW``."""
    return _service(sid, base=datetime.now(timezone.utc), **kwargs)


class ServiceListKeyboardTests(unittest.TestCase):
    def _list(self, services: list[UserService], ui: dict | None = None, frozen: frozenset[int] = frozenset()):
        return {b.callback_data: b for b in _buttons(kb.services_keyboard(services, ui, frozen_ids=frozen))}

    def test_ended_services_are_red_with_a_mark_for_the_reason(self) -> None:
        buttons = self._list([
            _service(1, status="expired"),
            _service(2, status="limited"),
            _service(3, status="disabled"),
            _service(4, cancelled=True),
        ])
        self.assertEqual(buttons["svc:view:1"].text, "⌛ svc1")
        self.assertEqual(buttons["svc:view:2"].text, "📉 svc2")
        self.assertEqual(buttons["svc:view:3"].text, "⛔ svc3")
        self.assertEqual(buttons["svc:view:4"].text, "🚫 svc4")
        self.assertEqual({b.style for b in buttons.values()}, {"danger"})

    def test_usable_services_keep_the_default_color(self) -> None:
        buttons = self._list(
            [
                _service(1),
                _live(2, expire_in=timedelta(days=1)),
                _service(3, status="on_hold"),
                _service(4, cancelling=True),
                _service(5, status="disabled"),
            ],
            frozen=frozenset({5}),
        )
        self.assertEqual(
            [b.text for b in buttons.values()], ["🔹 svc1", "⚠️ svc2", "⏳ svc3", "🕓 svc4", "⏸ svc5"]
        )
        self.assertEqual({b.style for b in buttons.values()}, {None})

    def test_shop_settings_change_both_list_colors(self) -> None:
        ui = {"btn_style_svc_list_inactive": "", "btn_style_svc_list_expiring": "primary"}
        buttons = self._list([_service(1, status="expired"), _live(2, expire_in=timedelta(days=1))], ui)
        self.assertIsNone(buttons["svc:view:1"].style)
        self.assertEqual(buttons["svc:view:2"].style, "primary")

    def test_hostile_style_setting_falls_back_to_no_color(self) -> None:
        buttons = self._list([_service(1, status="expired")], {"btn_style_svc_list_inactive": "<b>red</b>"})
        self.assertIsNone(buttons["svc:view:1"].style)

    def test_the_paged_list_passes_the_paused_services_through(self) -> None:
        markup = services_list_keyboard([_service(1, status="disabled")], {}, frozen_ids=frozenset({1}))
        self.assertEqual(_buttons(markup)[0].text, "⏸ svc1")


class ServiceCardRenewTests(unittest.TestCase):
    def _renew(self, **kwargs):
        return next(b for b in _buttons(service_card_keyboard(9, **kwargs)) if b.callback_data == "svc:renew:9")

    def test_an_ended_service_shows_renew_in_green(self) -> None:
        self.assertEqual(self._renew(ended=True).style, "success")

    def test_a_running_service_keeps_the_usual_renew_color(self) -> None:
        self.assertEqual(self._renew().style, "primary")

    def test_the_shop_can_recolor_the_ended_renew_button(self) -> None:
        self.assertEqual(self._renew(ui={"btn_style_svc_renew_inactive": "danger"}, ended=True).style, "danger")


class ServiceListLoadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=SHOP_ID, telegram_id=105, referral_code="shop5", role="reseller"),
                BotUser(id=OTHER_SHOP_ID, telegram_id=106, referral_code="shop6", role="reseller"),
                BotUser(id=CUSTOMER_ID, telegram_id=107, referral_code="cust", role="user", reseller_id=SHOP_ID),
                BotUser(id=OTHER_CUSTOMER_ID, telegram_id=108, referral_code="other", role="user"),
            ])
            await session.flush()
            rows = [
                (21, CUSTOMER_ID, SHOP_ID, "expired"),
                (22, CUSTOMER_ID, SHOP_ID, "active"),
                (23, CUSTOMER_ID, SHOP_ID, "disabled"),
                (24, CUSTOMER_ID, OTHER_SHOP_ID, "active"),
                (25, OTHER_CUSTOMER_ID, SHOP_ID, "disabled"),
                (26, CUSTOMER_ID, SHOP_ID, "disabled"),
            ]
            for sid, owner, shop, status in rows:
                session.add(UserService(
                    id=sid, bot_user_id=owner, pg_user_id=sid, pg_username=f"svc{sid}", remark="imported",
                    shop_id=shop, quota_status=status, quota_synced_at=NOW,
                ))
            await session.flush()
            resume_by = NOW + timedelta(days=5)
            session.add_all([
                ServiceFreeze(service_id=23, shop_id=SHOP_ID, user_id=CUSTOMER_ID, status="frozen",
                              remaining_seconds=3600, resume_by=resume_by),
                ServiceFreeze(service_id=25, shop_id=SHOP_ID, user_id=OTHER_CUSTOMER_ID, status="frozen",
                              remaining_seconds=3600, resume_by=resume_by),
                ServiceFreeze(service_id=26, shop_id=SHOP_ID, user_id=CUSTOMER_ID, status="done",
                              remaining_seconds=3600, resume_by=resume_by),
            ])
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_the_list_holds_only_this_shops_services_with_ended_ones_last(self) -> None:
        async with self.Session() as session:
            view = await load_service_list(session, CUSTOMER_ID, SHOP_ID)
        self.assertEqual([int(s.id) for s in view.services], [23, 22, 26, 21])
        self.assertEqual(view.frozen_ids, frozenset({23}))

    async def test_another_shop_and_another_customer_see_none_of_these_services(self) -> None:
        async with self.Session() as session:
            other_shop = await load_service_list(session, CUSTOMER_ID, OTHER_SHOP_ID)
            other_customer = await load_service_list(session, OTHER_CUSTOMER_ID, SHOP_ID)
        self.assertEqual([int(s.id) for s in other_shop.services], [24])
        self.assertEqual(other_shop.frozen_ids, frozenset())
        self.assertEqual([int(s.id) for s in other_customer.services], [25])

    async def test_a_finished_freeze_does_not_count_as_paused(self) -> None:
        async with self.Session() as session:
            self.assertEqual(await frozen_service_ids(session, [23, 26]), frozenset({23}))
            self.assertEqual(await frozen_service_ids(session, []), frozenset())

    async def test_the_card_pushes_renew_only_for_an_ended_unpaused_service(self) -> None:
        async with self.Session() as session:
            ended = await is_service_ended(session, await session.get(UserService, 21))
            paused = await is_service_ended(session, await session.get(UserService, 23))
            running = await is_service_ended(session, await session.get(UserService, 22))
        self.assertEqual((ended, paused, running), (True, False, False))


if __name__ == "__main__":
    unittest.main()
