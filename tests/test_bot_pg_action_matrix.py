"""Every change of a PasarGuard user or node from the bot needs its own permission, not only the page.

A role that may see users and nodes presses the buttons it was never shown: each tap is refused with an alert and
nothing reaches the panel.
"""

from __future__ import annotations

from app.services import bot_feedback_texts as feedback
from tests.bot_pg_case import BotPgCase

READ_ONLY = {"users": {"read": {"scope": 1}}, "nodes": {"read": True}}
USER_CHANGES = ("adm:pg:reset:9", "adm:pg:dis:9", "adm:pg:en:9", "adm:pg:rev:9", "adm:pg:u:9:delask", "adm:pg:u:9:del")
NODE_CHANGES = (
    "adm:pg:recon:3", "adm:pg:nreconall", "adm:pg:nsync:3", "adm:pg:nresetask:3", "adm:pg:nreset:3", "adm:pg:ntog:3",
    "adm:pg:ndelask:3", "adm:pg:ndel:3",
)


class BotPgActionMatrixTests(BotPgCase):
    async def test_a_read_only_role_changes_no_user_and_no_node(self) -> None:
        await self.as_representative(READ_ONLY)
        for data in (*USER_CHANGES, *NODE_CHANGES):
            with self.subTest(data=data):
                await self.press(data)
                self.assertEqual(self.alerts, [feedback.ACTION_NOT_ALLOWED])
        self.assertEqual(self.panel.writes, [])

    async def test_reading_needs_no_other_permission(self) -> None:
        await self.as_representative(READ_ONLY)
        for data, shown in (("adm:pg:u:9", "u9"), ("adm:pg:n:3", "DE")):
            with self.subTest(data=data):
                await self.press(data)
                self.assertEqual(self.alerts, [])
                self.assertIn(shown, self.text)

    async def test_the_action_reaches_the_panel_for_a_role_that_has_it(self) -> None:
        await self.as_representative({**READ_ONLY, "nodes": {"read": True, "reconnect": True}})
        calls: list[int] = []

        async def reconnect_node(node_id: int) -> None:
            calls.append(node_id)

        self.panel.reconnect_node = reconnect_node
        await self.press("adm:pg:recon:3")
        self.assertEqual(calls, [3])
