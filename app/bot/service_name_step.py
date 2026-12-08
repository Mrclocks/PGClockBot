"""The required name step between choosing a plan and the payment screen."""

from __future__ import annotations

from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardMarkup, Message

from app.bot.edit_mode import with_text_edit_row
from app.services.bot_text_render import button, heading_html, text_html
from app.services.bot_texts import SERVICE_NAME
from app.services.custom_service_name import NAME_RULES

ORDER_KEY = "service_name_order_id"


def service_name_prompt(ui: dict[str, str]) -> str:
    """The step's HTML: its editable title and guide, then the fixed naming rules."""
    return (
        f"{heading_html(ui, 'service_name_title')}\n"
        f"{text_html(ui, 'service_name_prompt')}\n"
        f"<i>{NAME_RULES}</i>"
    )


class ServiceNameStates(StatesGroup):
    name = State()


def service_name_keyboard(ui: dict[str, str], order_id: int) -> InlineKeyboardMarkup:
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [button(ui, "service_name_btn_random", callback_data=f"pay:namernd:{int(order_id)}")],
            # pay:back leaves checkout and reopens the plan step, like the payment screen's back.
            [button(ui, "service_name_btn_cancel", callback_data=f"pay:back:{int(order_id)}")],
        ]
    )
    return with_text_edit_row(markup, SERVICE_NAME.id)


async def show_service_name_step(
    message: Message, state: FSMContext | None, order_id: int, *, summary: str | None, ui: dict[str, str]
) -> None:
    # Local import: nav_inline loads the keyboard and hub modules, which import menu_nav.
    from app.bot.nav_inline import present_inline_only

    prompt = service_name_prompt(ui)
    body = f"{summary.strip()}\n\n{prompt}" if summary and summary.strip() else prompt
    await present_inline_only(message, text=body, inline=service_name_keyboard(ui, order_id))
    if state is not None:
        await state.set_state(ServiceNameStates.name)
        await state.update_data(**{ORDER_KEY: int(order_id)})
