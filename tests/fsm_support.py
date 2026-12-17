"""An in-memory stand-in for aiogram's FSMContext, for handler tests that run a whole flow."""

from __future__ import annotations

from typing import Any


class FakeState:
    """The FSM calls the editors make, kept in memory."""

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self.data: dict[str, Any] = dict(data or {})
        self.state: Any = None

    async def get_data(self) -> dict[str, Any]:
        return dict(self.data)

    async def update_data(self, data: dict[str, Any] | None = None, **kwargs: Any) -> None:
        self.data.update(data or {}, **kwargs)

    async def set_state(self, state: Any) -> None:
        self.state = state

    async def get_state(self) -> Any:
        return self.state

    async def clear(self) -> None:
        self.data, self.state = {}, None
