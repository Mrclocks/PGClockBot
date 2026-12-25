"""After startup, long-lived objects are left out of garbage collections."""

from __future__ import annotations

import gc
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
