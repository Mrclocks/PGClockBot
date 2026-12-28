"""After startup: long-lived objects are left out of garbage collections, routine job lines out of the log."""

from __future__ import annotations

import gc
import logging
import unittest

from app import main


class SettleTests(unittest.TestCase):
    def test_startup_objects_are_not_walked_again_and_new_garbage_still_is(self) -> None:
        self.addCleanup(gc.unfreeze)
        main.settle_startup_objects()
        self.assertGreater(gc.get_freeze_count(), 10_000)
        self.assertLess(len(gc.get_objects()), 10_000)

        loop: list[object] = []
        loop.append(loop)
        del loop
        self.assertGreaterEqual(gc.collect(), 1)


class JobLogTests(unittest.TestCase):
    def test_routine_runs_are_not_logged_but_problems_are(self) -> None:
        for executor in ("apscheduler.executors", "apscheduler.executors.default"):
            log = logging.getLogger(executor)
            self.assertFalse(log.isEnabledFor(logging.INFO), executor)
            self.assertTrue(log.isEnabledFor(logging.WARNING), executor)
            self.assertTrue(log.isEnabledFor(logging.ERROR), executor)
