"""The simulated chat leaves no shared state behind for the next test."""

from __future__ import annotations

import unittest

from app.services import chat_message_ledger
from tests.chat_sim import ChatSim


class ChatSimCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_stopping_gives_the_message_ledger_its_own_sessions_back(self) -> None:
        before = chat_message_ledger.writer.sessions
        sim = ChatSim(6301)
        await sim.start(owner=False)
        self.assertIs(chat_message_ledger.writer.sessions, sim.Session)
        await sim.stop()
        self.assertIs(chat_message_ledger.writer.sessions, before)
