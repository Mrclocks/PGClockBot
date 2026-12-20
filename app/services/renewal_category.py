"""Which plans a service may be renewed onto: only the plans of its own plan category.

The category is the product the customer bought (volume-based, unlimited, ...). A renewal keeps it:
the renewal list shows only that category's plans and an order for another category's plan is
refused, whatever would or would not carry over. A service whose own category has no active plan
left has nothing to renew onto and is bought again from the shop.

A shop can let renewals leave the category («تمدید از دسته‌های دیگر», renewal_category_settings):
such a renewal starts the service afresh on the new plan's panel groups, like a reservation from
another category.

A service without a category to keep renews onto any plan: one without a known plan, one bought
with a custom plan (which never gets a category), one bought before the shop had categories, or
one whose category was deleted. Restricting those to "uncategorized" plans would strand them as
soon as the shop puts every plan in a category.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.services.rich_text import button_display_text

# When nothing in the service's category can be renewed onto (at most 200 characters: a Telegram alert).
RENEWAL_UNAVAILABLE_TEMPLATE = (
    "امکان تمدید این سرویس وجود ندارد، چون پلن‌های دستهٔ آن دیگر برای تمدید عرضه نمی‌شوند. "
    "می‌توانید از «{buy_label}» یک سرویس جدید تهیه کنید."
)
OWN_CATEGORY_ONLY = "این سرویس فقط با پلن‌های دستهٔ خودش تمدید می‌شود؛ پلنی از همان دسته انتخاب کنید."
# A plan whose groups PasarGuard picks has no groups to move the service onto.
OTHER_CATEGORY_UNSUPPORTED = "این پلن گروه مشخصی در پنل ندارد و برای تمدید از دستهٔ دیگر قابل انتخاب نیست."
# Shown first in the preview of a renewal onto another category's plan.
OTHER_CATEGORY_NOTICE = (
    "⚠️ این پلن از دستهٔ دیگری است: سرویس به گروه‌های پلن جدید منتقل می‌شود و از نو شروع می‌شود؛ "
    "مانده حجم و زمان فعلی منتقل نمی‌شود."
)
# The shop's main-menu buy button, named in the alert so the customer can find it.
BUY_BUTTON_KEY = "btn_shop"
BUY_BUTTON_FALLBACK = "خرید سرویس"
_BUY_LABEL_LIMIT = 40


def _category(plan: Any) -> int | None:
    value = getattr(plan, "category_id", None)
    return None if value is None else int(value)


def keeps_category(current_plan: Any | None) -> bool:
    """Whether the service has a category its renewal must stay in."""
    return current_plan is not None and _category(current_plan) is not None


def may_renew_onto(current_plan: Any | None, target_plan: Any) -> bool:
    """Whether a service on ``current_plan`` may be renewed onto ``target_plan``."""
    return not keeps_category(current_plan) or _category(current_plan) == _category(target_plan)


def is_other_category(current_plan: Any | None, target_plan: Any) -> bool:
    """Whether ``target_plan`` leaves the category the service has to keep."""
    return not may_renew_onto(current_plan, target_plan)


def offered_plans(plans: list[Any], *, current_plan: Any | None) -> list[Any]:
    """The renewal list: the plans of the service's own category (every plan without one)."""
    return [p for p in plans if may_renew_onto(current_plan, p)]


def refuse_other_category(current_plan: Any | None, target_plan: Any) -> None:
    """Refuse renewing onto a plan of another category."""
    if not may_renew_onto(current_plan, target_plan):
        raise ValueError(OWN_CATEGORY_ONLY)


def _buy_label(settings: Mapping[str, Any] | None) -> str:
    """The buy button's words without its leading icons, short enough for a Telegram alert."""
    text = " ".join(button_display_text(str((settings or {}).get(BUY_BUTTON_KEY) or "")).split())
    start = next((i for i, ch in enumerate(text) if ch.isalnum()), len(text))
    return text[start:][:_BUY_LABEL_LIMIT].strip() or BUY_BUTTON_FALLBACK


def renewal_unavailable_text(settings: Mapping[str, Any] | None) -> str:
    """The alert for a service with nothing to renew onto, naming the shop's own buy button."""
    return RENEWAL_UNAVAILABLE_TEMPLATE.format(buy_label=_buy_label(settings))
