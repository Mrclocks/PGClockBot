"""A selected config keeps being monitored across the panel's upgrade, and only when it is provably the same one.

The fixture holds the same hosts read from PasarGuard 5.6 and, after its database was upgraded, from 6.0.
"""

from __future__ import annotations

import copy
import json
import time
import unittest
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.db.models import ConnectionMonitorState, ConnectionMonitorTarget
from app.services.connection_monitor_claims import claim_monitor_cycle
from app.services.connection_monitor_rekey import upgraded_config_keys
from app.services.connection_monitor_subscription import plan_monitor_configs, subscription_entries
from app.services.connection_monitor_sync import reconcile_monitor_plans
from tests.test_connection_monitor_worker import MonitorDatabaseCase

CATALOGS = json.loads((Path(__file__).parent / "fixtures/connection_monitor_upgrade.json").read_text())


def keys(configs: list[dict[str, Any]]) -> tuple[str, ...]:
    return tuple(entry.config_key for entry in subscription_entries(configs))


class UpgradedKeyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.before, self.after = copy.deepcopy(CATALOGS["before"]), copy.deepcopy(CATALOGS["after"])

    def renamed(self) -> dict[str, str]:
        return upgraded_config_keys(native_configs=self.after, selected_keys=keys(self.before))

    def test_every_reshaped_config_is_found_and_the_others_keep_their_key(self) -> None:
        (kcp, mux, plain), (new_kcp, new_mux, same) = keys(self.before), keys(self.after)
        self.assertEqual(plain, same)
        self.assertEqual(self.renamed(), {kcp: new_kcp, mux: new_mux})

    def test_every_old_concurrency_is_found(self) -> None:
        for old, raised in ((None, 128), (1, 128), (128, 128), (300, 300), (-1, 0)):
            with self.subTest(old=old):
                mux = self.before[1]["outbounds"][0]["mux"]
                mux.pop("concurrency", None)
                if old is not None:
                    mux["concurrency"] = old
                self.after[1]["outbounds"][0]["settings"]["multiplex"]["maxInnerConns"] = raised
                self.assertEqual(self.renamed()[keys(self.before)[1]], keys(self.after)[1])

    def test_a_changed_host_is_not_taken_for_the_old_one(self) -> None:
        for change in ({"address": "9.9.9.9"}, {"port": 1}):
            with self.subTest(change=change):
                self.after[1]["outbounds"][0]["settings"].update(change)
                self.assertNotIn(keys(self.before)[1], self.renamed())
        self.after[0]["remarks"] = "renamed"
        self.assertNotIn(keys(self.before)[0], self.renamed())

    def test_two_possible_configs_leave_the_choice_to_the_owner(self) -> None:
        twin = copy.deepcopy(self.after[1])
        self.after.append(twin)
        self.assertNotIn(keys(self.before)[1], self.renamed())

    def test_a_config_that_is_already_selected_is_not_selected_twice(self) -> None:
        selected = (*keys(self.before), keys(self.after)[1])
        self.assertNotIn(keys(self.before)[1], upgraded_config_keys(native_configs=self.after, selected_keys=selected))

    def test_a_large_catalog_stays_bounded(self) -> None:
        many = [{**copy.deepcopy(self.after[1]), "remarks": f"c{index}"} for index in range(1000)]
        started = time.monotonic()
        self.assertEqual(upgraded_config_keys(native_configs=many, selected_keys=("x" * 43,)), {})
        self.assertLess(time.monotonic() - started, 10)


class UpgradedTargetTests(MonitorDatabaseCase):
    async def _reconcile_after_upgrade(self, *extra: ConnectionMonitorTarget) -> list[ConnectionMonitorTarget]:
        before, after = CATALOGS["before"], CATALOGS["after"]
        async with self.Session() as session:
            session.add(ConnectionMonitorState(enabled=True, pg_user_id=900, pg_username="monitor-only",
                                               account_revision="one", subscription_token_enc="synthetic"))
            session.add_all([ConnectionMonitorTarget(subscription_key=key, test_enabled=True, is_public=True,
                                                     public_name="سرور", next_check_at=self.now) for key in keys(before)])
            session.add_all(extra)
            await session.commit()
            cycle = await claim_monitor_cycle(session, now=self.now)
        selected = keys(before)
        renamed = upgraded_config_keys(native_configs=after, selected_keys=selected)
        plans = plan_monitor_configs(native_configs=after, account_revision="one",
                                     selected_keys=tuple(renamed.get(key, key) for key in selected))
        async with self.Session() as session:
            self.assertTrue(await reconcile_monitor_plans(session, cycle, plans, now=self.now, renamed=renamed))
        async with self.Session() as session:
            return list((await session.scalars(select(ConnectionMonitorTarget).order_by(ConnectionMonitorTarget.id))).all())

    async def test_the_selection_stays_on_and_public_under_its_new_key(self) -> None:
        targets = await self._reconcile_after_upgrade()
        self.assertEqual(tuple(target.subscription_key for target in targets), keys(CATALOGS["after"]))
        self.assertTrue(all(target.test_enabled and target.is_public and target.generation for target in targets))

    async def test_a_paused_row_with_the_new_key_is_left_alone(self) -> None:
        paused = ConnectionMonitorTarget(subscription_key=keys(CATALOGS["after"])[1], test_enabled=False, next_check_at=self.now)
        _kcp, mux, _plain, untouched = await self._reconcile_after_upgrade(paused)
        self.assertFalse(mux.test_enabled)
        self.assertEqual((mux.subscription_key, untouched.test_enabled), (keys(CATALOGS["before"])[1], False))


del MonitorDatabaseCase
