"""Store conversation steps of bot users: one encrypted row per person, chat and bot.

The payload is JSON with small tags for the types the bot's steps really use beyond JSON (tuples, sets,
dates, ``Decimal``, bytes and dictionaries with non-text keys), so a step reads back as it was written.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotState
from app.services.secret_box import decrypt_secret, encrypt_secret

logger = logging.getLogger(__name__)

# A step older than this is forgotten; nobody resumes a form after a week.
STATE_MAX_AGE = timedelta(days=7)
_TAG = "__type__"


class UnstorableStep(TypeError):
    """The step holds something only this process understands (a live message, a client)."""


def _pack(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, list):
        return [_pack(item) for item in value]
    if isinstance(value, Mapping):
        if all(isinstance(key, str) for key in value) and _TAG not in value:
            return {str(key): _pack(item) for key, item in value.items()}
        return {_TAG: "dict", "v": [[_pack(key), _pack(item)] for key, item in value.items()]}
    if isinstance(value, (tuple, set, frozenset)):
        return {_TAG: type(value).__name__, "v": [_pack(item) for item in value]}
    if isinstance(value, datetime):
        return {_TAG: "datetime", "v": value.isoformat()}
    if isinstance(value, date):
        return {_TAG: "date", "v": value.isoformat()}
    if isinstance(value, Decimal):
        return {_TAG: "decimal", "v": str(value)}
    if isinstance(value, bytes):
        return {_TAG: "bytes", "v": base64.b64encode(value).decode("ascii")}
    raise UnstorableStep(type(value).__name__)


def _unpack(value: Any) -> Any:
    if isinstance(value, list):
        return [_unpack(item) for item in value]
    if not isinstance(value, dict):
        return value
    if _TAG not in value:
        return {key: _unpack(item) for key, item in value.items()}
    raw = value["v"]
    readers = {
        "dict": lambda: {_unpack(key): _unpack(item) for key, item in raw},
        "tuple": lambda: tuple(_unpack(item) for item in raw),
        "set": lambda: {_unpack(item) for item in raw},
        "frozenset": lambda: frozenset(_unpack(item) for item in raw),
        "datetime": lambda: datetime.fromisoformat(raw),
        "date": lambda: date.fromisoformat(raw),
        "decimal": lambda: Decimal(raw),
        "bytes": lambda: base64.b64decode(raw),
    }
    return readers[value[_TAG]]()


def seal_step(state: str | None, data: Mapping[str, Any]) -> str:
    """The stored form of a step; ``UnstorableStep`` when it cannot survive a restart."""
    sealed = encrypt_secret(json.dumps({"state": state, "data": _pack(data)}, ensure_ascii=False))
    if not sealed:
        raise UnstorableStep("encryption unavailable")
    return sealed


def open_step(payload: str) -> tuple[str | None, dict[str, Any]]:
    """A stored step; an unreadable one (another server's key) counts as no step."""
    plain = decrypt_secret(payload)
    if not plain:
        return None, {}
    try:
        content = json.loads(plain)
        return content["state"], _unpack(content["data"])
    except (ValueError, KeyError, TypeError):
        logger.warning("a stored bot step is unreadable and was ignored")
        return None, {}


async def load_step(session: AsyncSession, key: str) -> str | None:
    oldest = datetime.now(timezone.utc) - STATE_MAX_AGE
    return await session.scalar(select(BotState.payload).where(BotState.key == key, BotState.updated_at >= oldest))


async def save_steps(session: AsyncSession, steps: Mapping[str, str | None]) -> None:
    """Write several steps at once; ``None`` deletes the step. Commits."""
    finished = [key for key, payload in steps.items() if payload is None]
    if finished:
        await session.execute(delete(BotState).where(BotState.key.in_(finished)))
    now = datetime.now(timezone.utc)
    rows = [{"key": key, "payload": payload, "updated_at": now} for key, payload in steps.items() if payload is not None]
    if rows:
        upsert = insert(BotState).values(rows)
        await session.execute(upsert.on_conflict_do_update(
            index_elements=[BotState.key],
            set_={"payload": upsert.excluded.payload, "updated_at": upsert.excluded.updated_at},
        ))
    await session.commit()


async def purge_old_steps(session: AsyncSession) -> int:
    result = await session.execute(delete(BotState).where(BotState.updated_at < datetime.now(timezone.utc) - STATE_MAX_AGE))
    await session.commit()
    return int(result.rowcount or 0)
