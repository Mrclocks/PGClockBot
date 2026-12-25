"""The check that no panel write gives volume without a hold."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "volume_gate_check.py"
GATED_SOURCE = """
async def renew(session, pg):
    hold = await hold_user_change(session, pg)
    await pg.modify_user_by_id(1, {})
    await grant_volume_hold(session, hold)
"""


def _load():
    spec = importlib.util.spec_from_file_location("volume_gate_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class VolumeGateCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.check = _load()

    def problems(self, source: str, *, gated: set[str] = frozenset(), exempt: set[str] = frozenset()) -> list[str]:
        return self.check.find_problems({"a.py": source}, gated=frozenset(gated), gives_nothing=frozenset(exempt))

    def test_the_project_passes(self) -> None:
        self.assertEqual(self.check.main(), 0)

    def test_a_new_writer_fails_until_it_is_listed(self) -> None:
        self.assertEqual(len(self.problems(GATED_SOURCE)), 1)
        self.assertEqual(self.problems(GATED_SOURCE, gated={"a.py::renew"}), [])
        self.assertEqual(self.problems(GATED_SOURCE, exempt={"a.py::renew"}), [])

    def test_a_method_that_is_handed_on_counts_as_a_call(self) -> None:
        self.assertEqual(len(self.problems("class A:\n    async def f(self, pg):\n        run(pg.reset_user_by_id)\n")), 1)

    def test_a_listed_writer_without_hold_or_grant_fails(self) -> None:
        bare = "async def renew(pg):\n    await pg.modify_user_by_id(1, {})\n"
        self.assertEqual(len(self.problems(bare, gated={"a.py::renew"})), 2)

    def test_an_entry_that_is_gone_must_leave_the_list(self) -> None:
        self.assertEqual(len(self.problems("x = 1\n", gated={"a.py::renew"})), 1)


if __name__ == "__main__":
    unittest.main()
