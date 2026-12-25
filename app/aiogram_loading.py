"""Load aiogram so that a Telegram type's pydantic schema is built when it is first used.

aiogram builds the schemas of all its several hundred types while it is imported. The bots use a small part
of them, and the rest is about a third of the service's memory. aiogram already marks its types as "build
later"; here that is what happens: the build-everything step of the import is skipped, and each type builds
itself on first use with the same names aiogram would have given it.

``load_aiogram`` must run before anything else imports aiogram. If any step fails, or the result cannot read
a sample update, the half-made modules are dropped and aiogram loads its normal way, so an aiogram or
pydantic release that works differently costs memory, not the bots. ``TELEGRAM_SCHEMAS_AT_START=1`` in
``.env`` switches the normal way on.
"""

from __future__ import annotations

import importlib
import logging
import sys
import threading
import typing
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pydantic

logger = logging.getLogger(__name__)

PACKAGE = "aiogram"
SAMPLE_UPDATE = {
    "update_id": 1,
    "message": {
        "message_id": 1,
        "date": 1,
        "chat": {"id": 1, "type": "private"},
        "from": {"id": 1, "is_bot": False, "first_name": "sample"},
        "text": "/start",
        "reply_markup": {"inline_keyboard": [[{"text": "sample", "callback_data": "sample"}]]},
    },
}


def load_aiogram(*, on_demand: bool = True) -> bool:
    """Import aiogram; True when its schemas are built on demand, False when it loaded its normal way."""
    if not on_demand or PACKAGE in sys.modules:
        return False
    try:
        with _schemas_left_for_later():
            types = importlib.import_module(f"{PACKAGE}.types")
        _build_on_first_use(types)
        _check(types)
    except Exception:  # noqa: BLE001 - whatever differs in another release, the normal import still works
        logger.warning("Telegram types cannot be built on demand; loading all of them", exc_info=True)
        _forget_aiogram()
        importlib.import_module(PACKAGE)
        return False
    return True


@contextmanager
def _schemas_left_for_later() -> Iterator[None]:
    """While aiogram is imported, its request to build every type does nothing; other models are untouched."""
    original = pydantic.BaseModel.__dict__["model_rebuild"]

    def skip_aiogram(cls: type[pydantic.BaseModel], **options: Any) -> bool | None:
        if _is_aiogram(cls):
            return None
        # One more frame than usual lies between the caller and pydantic.
        options["_parent_namespace_depth"] = options.get("_parent_namespace_depth", 2) + 1
        return original.__func__(cls, **options)

    pydantic.BaseModel.model_rebuild = classmethod(skip_aiogram)  # type: ignore[method-assign, assignment]
    try:
        yield
    finally:
        pydantic.BaseModel.model_rebuild = original  # type: ignore[method-assign]


def _is_aiogram(cls: type) -> bool:
    return cls.__module__.split(".", 1)[0] == PACKAGE


def _build_on_first_use(types: Any) -> None:
    """Give aiogram's base classes a ``model_rebuild`` that knows the names their annotations use."""
    from aiogram.client.default import Default
    from aiogram.methods.base import Response, TelegramMethod
    from aiogram.types.base import TelegramObject

    names: dict[str, Any] = {name: getattr(types, name) for name in types.__all__}
    names.update(List=list, Optional=typing.Optional, Union=typing.Union, Literal=typing.Literal, Default=Default)
    rebuild = classmethod(_rebuild_with(names, pydantic.BaseModel.__dict__["model_rebuild"].__func__))
    for base in (TelegramObject, TelegramMethod, Response):
        base.model_rebuild = rebuild


def _rebuild_with(names: dict[str, Any], build: Callable[..., bool | None]) -> Callable[..., bool | None]:
    # Two threads may meet the same type first; pydantic before 2.14 does not serialize the builds itself.
    one_at_a_time = threading.RLock()

    def model_rebuild(
        cls: type[pydantic.BaseModel],
        *,
        force: bool = False,
        raise_errors: bool = True,
        _parent_namespace_depth: int = 2,
        _types_namespace: dict[str, Any] | None = None,
    ) -> bool | None:
        # ``_parent_namespace_depth`` is pydantic's own argument for finding names; ``names`` has them all.
        with one_at_a_time:
            namespace = {**names, **(_types_namespace or {})}
            return build(cls, force=force, raise_errors=raise_errors, _types_namespace=namespace)

    return model_rebuild


def _check(types: Any) -> None:
    """Read and write the most used types once; this also has them ready before the first customer."""
    from aiogram.methods import SendMessage
    from aiogram.methods.base import Response

    update = types.Update.model_validate(SAMPLE_UPDATE)
    if update.message.text != SAMPLE_UPDATE["message"]["text"]:
        raise RuntimeError("a sample update was not read back correctly")
    sent = SendMessage(chat_id=1, text="sample", reply_markup=update.message.reply_markup)
    sent.model_dump(warnings=False)
    Response[types.Message].model_validate({"ok": True, "result": SAMPLE_UPDATE["message"]})


def _forget_aiogram() -> None:
    for name in [name for name in sys.modules if name == PACKAGE or name.startswith(f"{PACKAGE}.")]:
        del sys.modules[name]
