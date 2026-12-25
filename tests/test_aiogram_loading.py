"""Telegram types built on demand are the same types, and anything unexpected falls back to aiogram's own way."""

from __future__ import annotations

import subprocess
import sys
import threading
import unittest
from pathlib import Path

from app.config import Settings

ROOT = Path(__file__).resolve().parents[1]
FALLBACK_NOTE = "cannot be built on demand"


def _run(code: str) -> subprocess.CompletedProcess[str]:
    """Run ``code`` in a new process, where aiogram is not imported yet."""
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120)


class OnDemandTests(unittest.TestCase):
    def _output(self, code: str) -> str:
        done = _run(code)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        return done.stdout.strip()

    def test_types_are_built_only_when_used(self) -> None:
        out = self._output(
            "from app.aiogram_loading import load_aiogram\n"
            "assert load_aiogram() is True\n"
            "from aiogram import types\n"
            "waiting = [n for n in types.__all__ if getattr(getattr(types, n), '__pydantic_complete__', None) is False]\n"
            "print(len(waiting) > 200, types.Update.__pydantic_complete__)\n"
            "poll = types.Poll.model_validate({'id': '1', 'question': 'q', 'options': [], 'total_voter_count': 0,\n"
            "    'is_closed': False, 'is_anonymous': True, 'type': 'regular', 'allows_multiple_answers': False,\n"
            "    'allows_revoting': False, 'members_only': False})\n"
            "print(poll.question, types.Poll.__pydantic_complete__)\n"
        )
        self.assertEqual(out.splitlines(), ["True True", "q True"])

    def test_every_type_and_method_of_the_installed_aiogram_can_be_built(self) -> None:
        out = self._output(
            "import pydantic\n"
            "from app.aiogram_loading import load_aiogram\n"
            "assert load_aiogram() is True\n"
            "from aiogram import methods, types\n"
            "from aiogram.methods.base import Response\n"
            "built = 0\n"
            "for module in (types, methods):\n"
            "    for name in module.__all__:\n"
            "        item = getattr(module, name)\n"
            "        if isinstance(item, type) and issubclass(item, pydantic.BaseModel):\n"
            "            item.model_rebuild(raise_errors=True)\n"
            "            assert item.__pydantic_complete__, name\n"
            "            built += 1\n"
            "            answer = item.__dict__.get('__returning__')\n"
            "            if answer is not None and not isinstance(answer, property):\n"
            "                assert Response[answer].__pydantic_complete__, name\n"
            "print(built > 400)\n"
        )
        self.assertEqual(out, "True")

    def test_other_pydantic_models_are_left_alone(self) -> None:
        out = self._output(
            "import pydantic\n"
            "before = pydantic.BaseModel.__dict__['model_rebuild']\n"
            "from app.aiogram_loading import load_aiogram\n"
            "load_aiogram()\n"
            "print(pydantic.BaseModel.__dict__['model_rebuild'] is before)\n"
        )
        self.assertEqual(out, "True")

    def test_the_switch_loads_aiogram_its_normal_way(self) -> None:
        out = self._output(
            "from app.aiogram_loading import load_aiogram\n"
            "print(load_aiogram(on_demand=False))\n"
            "from aiogram import types\n"
            "print(types.Poll.__pydantic_complete__)\n"
        )
        self.assertEqual(out.splitlines(), ["False", "True"])

    def test_a_failure_at_any_step_falls_back_to_the_normal_import(self) -> None:
        for step in ("_build_on_first_use", "_check"):
            with self.subTest(step=step):
                done = _run(
                    "import pydantic\n"
                    "before = pydantic.BaseModel.__dict__['model_rebuild']\n"
                    "from app import aiogram_loading\n"
                    "def broken(*_args):\n"
                    "    raise RuntimeError('another release')\n"
                    f"aiogram_loading.{step} = broken\n"
                    "print(aiogram_loading.load_aiogram())\n"
                    "from aiogram import types\n"
                    "from aiogram.methods import SendMessage\n"
                    "assert pydantic.BaseModel.__dict__['model_rebuild'] is before\n"
                    "print(types.Poll.__pydantic_complete__, SendMessage(chat_id=1, text='x').model_dump()['text'])\n"
                )
                self.assertEqual(done.returncode, 0, done.stderr[-2000:])
                self.assertEqual(done.stdout.split(), ["False", "True", "x"])
                self.assertIn(FALLBACK_NOTE, done.stderr)

    def test_an_aiogram_that_is_already_loaded_is_not_touched(self) -> None:
        out = self._output(
            "import aiogram\n"
            "from app.aiogram_loading import load_aiogram\n"
            "print(load_aiogram(), aiogram.types.Poll.__pydantic_complete__)\n"
        )
        self.assertEqual(out, "False True")


class ThreadTests(unittest.TestCase):
    def test_threads_that_meet_a_type_first_all_get_it(self) -> None:
        from aiogram import types

        results: list[str] = []
        start = threading.Barrier(8)

        def use() -> None:
            start.wait()
            results.append(types.ChatInviteLink.model_validate({
                "invite_link": "x", "creator": {"id": 1, "is_bot": False, "first_name": "u"},
                "creates_join_request": False, "is_primary": True, "is_revoked": False,
            }).invite_link)

        threads = [threading.Thread(target=use) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results, ["x"] * 8)


class SwitchTests(unittest.TestCase):
    def test_the_switch_is_off_by_default_and_a_typo_does_not_stop_the_service(self) -> None:
        for raw, expected in (("", False), ("maybe", False), ("0", False), ("1", True), ("yes", True)):
            with self.subTest(raw=raw):
                self.assertIs(Settings(_env_file=None, TELEGRAM_SCHEMAS_AT_START=raw).telegram_schemas_at_start, expected)
        self.assertIs(Settings(_env_file=None).telegram_schemas_at_start, False)


class StartupOrderTests(unittest.TestCase):
    def test_the_config_module_does_not_import_aiogram(self) -> None:
        """``run.py`` reads the switch before it loads aiogram."""
        done = _run("import sys, app.config, app.aiogram_loading; print('aiogram' in sys.modules)")
        self.assertEqual(done.stdout.strip(), "False", done.stderr[-2000:])
