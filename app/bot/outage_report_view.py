"""The customer's outage report form: its state between taps and the screen of each step.

The form is one message edited in place: categories -> configs -> operators -> province ->
summary. A step with a single possible answer is skipped, and a customer who reported before
starts with their last operators and province already filled (they can change them on the
summary). The state holds indexes into the options read when the form opened, never ids typed
by the customer; the handler checks the chosen configs again before storing the report.
"""

from __future__ import annotations

import html
from dataclasses import asdict, dataclass, field
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot import keyboards as kb
from app.services.numbers import to_fa_digits
from app.services.outage_catalog import OutageChoice, operator_label, province_label
from app.services.outage_options import OutageOptions
from app.services.outage_settings import OutagePolicy

STATE_KEY = "outage_form"
CALLBACK = "otg"
SUPPORT_HOME = "nv:s:home"
CATEGORIES, CONFIGS, OPERATORS, PROVINCE, SUMMARY = "c", "h", "o", "p", "v"
TITLE = "🚨 <b>گزارش قطعی</b>"
BUTTON_TEXT_MAX = 60
_PROMPTS = {
    CATEGORIES: "سرویسی که وصل نمی‌شود از کدام دسته است؟ یک یا چند دسته را بزنید.",
    CONFIGS: "کدام کانفیگ‌ها وصل نمی‌شوند؟ نام‌ها همان‌هایی است که در برنامهٔ اتصال می‌بینید.",
    OPERATORS: "با کدام اینترنت وصل نمی‌شوید؟ اگر چند اینترنت را امتحان کرده‌اید، همه را بزنید.",
    PROVINCE: "در کدام استان هستید؟",
}
_COLUMNS = {CATEGORIES: 2, CONFIGS: 1, OPERATORS: 2, PROVINCE: 3}
EMPTY_PICK = "دست‌کم یک گزینه را انتخاب کنید."


@dataclass(slots=True)
class ReportFlow:
    categories: list[str]
    category_configs: list[list[int]]
    config_names: list[str]
    config_hosts: list[list[int]]
    picked_categories: list[int] = field(default_factory=list)
    picked_configs: list[int] = field(default_factory=list)
    operators: list[str] = field(default_factory=list)
    province: str = ""
    location_remembered: bool = False

    @classmethod
    def start(cls, options: OutageOptions, policy: OutagePolicy, last: tuple[tuple[str, ...], str] | None) -> ReportFlow:
        flow = cls(
            categories=[c.name for c in options.categories],
            category_configs=[list(c.config_indexes) for c in options.categories],
            config_names=[c.name for c in options.configs],
            config_hosts=[list(c.host_ids) for c in options.configs],
        )
        if len(flow.categories) == 1:
            flow.picked_categories = [0]
        flow.keep_reachable_configs()
        if last:
            operators = [key for key in last[0] if key in {c.key for c in policy.operators}]
            if operators and last[1] in {c.key for c in policy.provinces}:
                flow.operators, flow.province, flow.location_remembered = operators, last[1], True
        return flow

    @classmethod
    def load(cls, data: Any) -> ReportFlow | None:
        try:
            return cls(**data) if isinstance(data, dict) else None
        except TypeError:
            return None

    def dump(self) -> dict[str, Any]:
        return asdict(self)

    def reachable_configs(self) -> list[int]:
        chosen = {i for c in self.picked_categories if 0 <= c < len(self.category_configs) for i in self.category_configs[c]}
        return sorted(chosen)

    def keep_reachable_configs(self) -> None:
        reachable = self.reachable_configs()
        if len(reachable) == 1:
            self.picked_configs = reachable
        else:
            self.picked_configs = [i for i in self.picked_configs if i in reachable]

    def steps(self) -> list[str]:
        shown = []
        if len(self.categories) > 1:
            shown.append(CATEGORIES)
        if len(self.config_names) > 1:
            shown.append(CONFIGS)
        if not self.location_remembered:
            shown += [OPERATORS, PROVINCE]
        return shown

    def first_step(self) -> str:
        shown = self.steps()
        return shown[0] if shown else SUMMARY

    def next_step(self, step: str) -> str:
        shown = self.steps()
        return shown[shown.index(step) + 1] if step in shown and shown.index(step) + 1 < len(shown) else SUMMARY

    def previous_step(self, step: str) -> str | None:
        """The step before ``step``; ``None`` means leave the form for the support menu."""
        shown = self.steps()
        if step == SUMMARY:
            return shown[-1] if shown else None
        position = shown.index(step) if step in shown else 0
        return shown[position - 1] if position > 0 else None

    def picked(self, step: str) -> list[Any]:
        return {CATEGORIES: self.picked_categories, CONFIGS: self.picked_configs, OPERATORS: self.operators}[step]

    def toggle(self, step: str, value: Any) -> None:
        chosen = self.picked(step)
        chosen.remove(value) if value in chosen else chosen.append(value)
        if step == CATEGORIES:
            self.keep_reachable_configs()

    def toggle_all(self, step: str, values: list[Any]) -> None:
        chosen = self.picked(step)
        everything = set(values) <= set(chosen)
        chosen[:] = [] if everything else list(values)
        if step == CATEGORIES:
            self.keep_reachable_configs()

    def is_bulk(self) -> bool:
        return len(self.config_names) > 1 and set(self.picked_configs) >= set(range(len(self.config_names)))

    def chosen_hosts(self) -> dict[int, str]:
        hosts: dict[int, str] = {}
        for index in self.picked_configs:
            if 0 <= index < len(self.config_names):
                hosts.update({int(host): self.config_names[index] for host in self.config_hosts[index]})
        return hosts

    def ready(self) -> bool:
        return bool(self.picked_configs and self.operators and self.province)


def _cb(*parts: object) -> str:
    return ":".join((CALLBACK, *(str(p) for p in parts)))


def _back(flow: ReportFlow, step: str) -> str:
    """«بازگشت» goes one step back, and from the first screen to the support menu."""
    return _cb("b", step) if flow.previous_step(step) else SUPPORT_HOME


def _mark(on: bool) -> str:
    return "✅" if on else "⬜️"


def _rows(buttons: list[InlineKeyboardButton], columns: int) -> list[list[InlineKeyboardButton]]:
    return [buttons[i:i + columns] for i in range(0, len(buttons), columns)]


def step_choices(flow: ReportFlow, step: str, policy: OutagePolicy) -> list[tuple[Any, str]]:
    """(value, label) of every choice of a step; the value is what the state stores."""
    if step == CATEGORIES:
        return list(enumerate(flow.categories))
    if step == CONFIGS:
        return [(i, flow.config_names[i]) for i in flow.reachable_configs()]
    choices: tuple[OutageChoice, ...] = policy.operators if step == OPERATORS else policy.provinces
    return [(c.key, c.button) for c in choices]


def _heading(flow: ReportFlow, step: str) -> str:
    shown = flow.steps()
    number = f"مرحله {to_fa_digits(shown.index(step) + 1)} از {to_fa_digits(len(shown))}"
    return f"{TITLE} · {number}\n\n{_PROMPTS[step]}"


def step_screen(flow: ReportFlow, step: str, policy: OutagePolicy, ui: dict | None) -> tuple[str, InlineKeyboardMarkup]:
    choices = step_choices(flow, step, policy)
    rows: list[list[InlineKeyboardButton]] = []
    if step == PROVINCE:
        buttons = [
            InlineKeyboardButton(text=(f"📍 {label}" if key == flow.province else label)[:BUTTON_TEXT_MAX], callback_data=_cb("t", step, i))
            for i, (key, label) in enumerate(choices)
        ]
    else:
        chosen = flow.picked(step)
        everything = bool(choices) and {value for value, _ in choices} <= set(chosen)
        rows.append([InlineKeyboardButton(text="✖️ برداشتن همه" if everything else "☑️ انتخاب همه", callback_data=_cb("a", step))])
        buttons = [
            InlineKeyboardButton(text=f"{_mark(value in chosen)} {label}"[:BUTTON_TEXT_MAX], callback_data=_cb("t", step, i))
            for i, (value, label) in enumerate(choices)
        ]
    rows += _rows(buttons, _COLUMNS[step])
    nav = [kb.back_button(ui, _back(flow, step))]
    if step != PROVINCE:
        nav.append(InlineKeyboardButton(text="✅ ادامه", callback_data=_cb("n", step), style="primary"))
    rows.append(nav)
    return _heading(flow, step), InlineKeyboardMarkup(inline_keyboard=rows)


def _names(names: list[str]) -> str:
    shown = "، ".join(html.escape(name) for name in names[:5])
    return shown + (f" و {to_fa_digits(len(names) - 5)} کانفیگ دیگر" if len(names) > 5 else "")


def summary_screen(flow: ReportFlow, ui: dict | None, *, notify_reporters: bool) -> tuple[str, InlineKeyboardMarkup]:
    configs = [flow.config_names[i] for i in flow.picked_configs if 0 <= i < len(flow.config_names)]
    tail = "با ثبت، گزارش برای پشتیبانی فرستاده می‌شود"
    tail += " و وقتی مشکل رفع شد همین‌جا خبرتان می‌کنیم." if notify_reporters else "."
    text = (
        f"{TITLE} · بررسی نهایی\n\n"
        f"🔌 کانفیگ: {'همهٔ کانفیگ‌ها' if flow.is_bulk() else _names(configs)}\n"
        f"📶 اینترنت: {'، '.join(operator_label(key) for key in flow.operators)}\n"
        f"📍 استان: {province_label(flow.province)}\n\n{tail}"
    )
    rows = [
        [InlineKeyboardButton(text="✅ ثبت گزارش", callback_data=_cb("send"), style="success")],
        [InlineKeyboardButton(text="✏️ تغییر اینترنت یا استان", callback_data=_cb("e"))],
        [kb.back_button(ui, _back(flow, SUMMARY))],
    ]
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def done_screen(added: int, *, notify_reporters: bool, ui: dict | None) -> tuple[str, InlineKeyboardMarkup]:
    if added:
        text = "✅ <b>گزارش شما ثبت شد</b>\n\nممنون که خبر دادید؛ پشتیبانی پیگیری می‌کند."
        if notify_reporters:
            text += "\nوقتی مشکل رفع شد، همین‌جا خبرتان می‌کنیم."
    else:
        text = "ℹ️ <b>این گزارش قبلاً ثبت شده است</b>\n\nقطعی همین کانفیگ‌ها را به‌تازگی گزارش داده‌اید و در حال بررسی است."
    return text, InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(ui, SUPPORT_HOME)]])
