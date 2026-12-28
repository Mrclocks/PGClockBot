"""Conversation state kept in memory and copied to PostgreSQL, so a restart does not lose a person's step.

Memory answers every read after the first one and the copy is written in the background: a handler never
waits for it and never holds a second database connection. A step that cannot be stored (it holds a live
object) works as before until the next restart.
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import SessionLocal
from app.py_compat import TIMEOUT_ERRORS
from app.services.bot_states import UnstorableStep, load_step, open_step, save_steps, seal_step
from app.services.restore_gate import gate_closed

logger = logging.getLogger(__name__)

CACHED_PEOPLE = 20_000
WRITE_BATCH = 200
WRITE_RETRY_SEC = 5.0


@dataclass(slots=True)
class _Step:
    state: str | None = None
    data: dict[str, Any] = field(default_factory=dict)
    # Whether a row for this person may exist, so an idle person's updates write nothing.
    stored: bool = False

    @property
    def empty(self) -> bool:
        return self.state is None and not self.data


def row_key(key: StorageKey) -> str:
    # Python 3.10 servers get aiogram 3.31, the last release for it, whose keys do not know guests yet.
    is_guest = getattr(key, "is_guest", False)
    parts = (key.bot_id, key.chat_id, key.user_id, key.thread_id or "", key.business_connection_id or "", key.destiny,
             "guest" if is_guest else "")
    return ":".join(str(part) for part in parts)[:200]


class PostgresStateStorage(BaseStorage):
    def __init__(self, session_factory: Callable[[], AsyncSession] = SessionLocal, *, cached: int = CACHED_PEOPLE) -> None:
        self._sessions = session_factory
        self._cached = cached
        self._steps: OrderedDict[str, _Step] = OrderedDict()
        self._loading: dict[str, asyncio.Task[_Step]] = {}
        self._dirty: set[str] = set()
        self._writer: asyncio.Task[None] | None = None
        self._closing = asyncio.Event()

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        name = row_key(key)
        step = await self._step(name)
        value = state.state if isinstance(state, State) else state
        if step.state != value:
            step.state = value
            self._changed(name)

    async def get_state(self, key: StorageKey) -> str | None:
        return (await self._step(row_key(key))).state

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        if not isinstance(data, dict):
            raise TypeError(f"data must be a dict, not {type(data).__name__}")
        name = row_key(key)
        step = await self._step(name)
        if data or step.data:
            step.data = data.copy()
            self._changed(name)

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        return (await self._step(row_key(key))).data.copy()

    async def close(self) -> None:
        """Write what is still waiting, once, without the pause between retries."""
        self._closing.set()
        if self._writer is not None:
            await self._writer
        if self._dirty:
            await self._write(self._take_batch())

    async def _step(self, name: str) -> _Step:
        step = self._steps.get(name)
        if step is not None:
            self._steps.move_to_end(name)
            return step
        # Two updates of one person arriving together must share one step, not load two.
        loading = self._loading.get(name)
        if loading is None:
            loading = self._loading[name] = asyncio.create_task(self._load(name))
        return await asyncio.shield(loading)

    async def _load(self, name: str) -> _Step:
        if gate_closed():
            # A restore is replacing the database: every update only gets the notice, so nothing is kept.
            self._loading.pop(name, None)
            return _Step()
        try:
            async with self._sessions() as session:
                payload = await load_step(session, name)
            state, data = open_step(payload) if payload else (None, {})
            step = _Step(state=state, data=data, stored=payload is not None)
        except Exception:  # noqa: BLE001 - a lost step must not cost the person their message
            logger.warning("a bot step could not be read; the person starts over", exc_info=True)
            step = _Step()
        finally:
            self._loading.pop(name, None)
        self._steps[name] = step
        self._evict()
        return step

    def _evict(self) -> None:
        for name in list(self._steps)[: max(0, len(self._steps) - self._cached)]:
            if name not in self._dirty:
                del self._steps[name]

    def _changed(self, name: str) -> None:
        self._dirty.add(name)
        if self._writer is None or self._writer.done():
            self._writer = asyncio.create_task(self._drain(), name="bot-state-writer")

    def _take_batch(self) -> list[str]:
        batch = list(self._dirty)[:WRITE_BATCH]
        self._dirty.difference_update(batch)
        return batch

    async def _drain(self) -> None:
        while self._dirty:
            batch = self._take_batch()
            if await self._write(batch):
                continue
            self._dirty.update(batch)
            try:
                await asyncio.wait_for(self._closing.wait(), WRITE_RETRY_SEC)
            except TIMEOUT_ERRORS:
                continue
            return

    async def _write(self, names: list[str]) -> bool:
        payloads: dict[str, str | None] = {}
        for name in names:
            step = self._steps.get(name)
            if step is None or (step.empty and not step.stored):
                continue
            payloads[name] = None if step.empty else self._sealed(step)
            step.stored = payloads[name] is not None
        if not payloads:
            return True
        if gate_closed():
            return False
        try:
            async with self._sessions() as session:
                await save_steps(session, payloads)
        except Exception:  # noqa: BLE001 - memory still has the steps; the writer tries again
            logger.warning("bot steps could not be stored; trying again", exc_info=True)
            for name in payloads:
                self._steps[name].stored = True
            return False
        return True

    @staticmethod
    def _sealed(step: _Step) -> str | None:
        try:
            return seal_step(step.state, step.data)
        except UnstorableStep as exc:
            # Better no step after a restart than half of one.
            logger.info("bot step %s stays in memory only (%s)", step.state, exc)
            return None
