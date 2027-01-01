"""A whole move of each supported bot with a few thousand rows, compared person by person."""

from __future__ import annotations

import asyncio
import io
import tarfile
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from sqlalchemy import func, select

from app.db.models import BotUser, Setting, UserService
from app.services.bot_migration.bundle import read_bundle
from app.services.bot_migration.panel_snapshot import read_panel
from app.services.bot_migration.planning import Choices, MigrationPlan, build_plan
from app.services.bot_migration.writer import MigrationRefused, _Writer, write_plan
from tests.bot_migration_large import BOTS, GROUP, OldBot, arrived, differences, mirza_bot, shop_files
from tests.bot_migration_support import PANEL_URL, FakePanel, dump, panel_row
from tests.postgres_support import PostgresTestCase

PEOPLE = 600


def export(bot: OldBot) -> Any:
    files = {"database.sql": dump(bot.tables), **shop_files(bot)}
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "export.tar.gz"
        with tarfile.open(path, "w:gz") as archive:
            for name, text in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(text.encode())
                archive.addfile(info, io.BytesIO(text.encode()))
        return read_bundle(path).data


def panel_of(bot: OldBot) -> FakePanel:
    panel = FakePanel(groups={GROUP: "vip"})
    panel.users = [panel_row(panel_id, name) for panel_id, name in bot.panel_users.items()]
    return panel


async def plan_of(bot: OldBot) -> MigrationPlan:
    data = await asyncio.to_thread(export, bot)
    return build_plan(data, await read_panel(panel_of(bot)), Choices(gb_price=2000), panel_url=PANEL_URL)


class RehearsalTests(PostgresTestCase):
    async def check(self, kind: str) -> None:
        bot = BOTS[kind](PEOPLE)
        plan = await plan_of(bot)
        async with self.Session() as session:
            await write_plan(session, plan, phone_secret="s")
            self.assertEqual(differences(bot.expected, await arrived(session)), [])

    async def test_every_person_of_mirza_arrives_with_what_is_theirs(self) -> None:
        await self.check("mirza")

    async def test_every_person_of_faoxima_arrives_with_what_is_theirs(self) -> None:
        await self.check("faoxima")

    async def test_every_person_of_pasarguardbot_arrives_with_what_is_theirs(self) -> None:
        await self.check("pasarguardbot")

    async def test_every_person_of_ddbot_arrives_with_what_is_theirs(self) -> None:
        await self.check("ddbot")

    async def test_two_services_that_swapped_owners_stop_the_import(self) -> None:
        plan = await plan_of(mirza_bot(60))
        write_services = _Writer.services

        async def swapped(writer: _Writer) -> None:
            await write_services(writer)
            first, second = (await writer.session.scalars(
                select(UserService).where(UserService.pg_username.in_(["u2_0", "u3_0"])))).all()
            first.bot_user_id, second.bot_user_id = second.bot_user_id, first.bot_user_id

        async with self.Session() as session:
            with patch.object(_Writer, "services", swapped), self.assertRaises(MigrationRefused):
                await write_plan(session, plan, phone_secret="s")
            self.assertEqual(await session.scalar(select(func.count()).select_from(UserService)), 0)

    async def test_an_import_cut_off_at_any_step_leaves_nothing_and_can_run_again(self) -> None:
        bot = mirza_bot(60)
        plan = await plan_of(bot)
        for step in ("contacts_and_trials", "balances", "services", "history", "representatives", "verify"):
            with self.subTest(step=step):
                async with self.Session() as session:
                    with patch.object(_Writer, step, side_effect=asyncio.CancelledError), self.assertRaises(asyncio.CancelledError):
                        await write_plan(session, plan, phone_secret="s")
                async with self.Session() as session:
                    left = [await session.scalar(select(func.count()).select_from(model)) for model in (BotUser, UserService, Setting)]
                self.assertEqual(left, [0, 0, 0])
        async with self.Session() as session:
            await write_plan(session, plan, phone_secret="s")
            self.assertEqual(differences(bot.expected, await arrived(session)), [])


if __name__ == "__main__":
    unittest.main()
