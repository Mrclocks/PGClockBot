"""Why staff see no other plan for a customer's service, and where it is put right.

The panel, the bot and the Mini App show the same words; each has its own link to the place.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.authz import AuthzContext, can_shop
from app.services.orders import list_active_plans
from app.services.plan_panel_groups import plan_names_groups
from app.services.renewal_category_settings import allows_other_category
from app.services.users import get_all_settings

FIX_SETTING, FIX_PLANS = "setting", "plans"
PLANS_PERMISSION, SETTINGS_PERMISSION = "plans", "shop_settings"
FIX_PERMISSIONS = {FIX_SETTING: SETTINGS_PERMISSION, FIX_PLANS: PLANS_PERMISSION}
FIX_LABELS = {FIX_SETTING: "تنظیم تمدید از دسته‌های دیگر", FIX_PLANS: "پلن‌ها"}
PLANS_PATH = "/plans"
SETTING_QUERY = "?tab=service_actions#renewal-category"


@dataclass(frozen=True, slots=True)
class NoOtherPlan:
    text: str
    hint: str
    fix: str

    @property
    def fix_label(self) -> str:
        return FIX_LABELS[self.fix]


ONLY_PLAN = NoOtherPlan(
    "پلن فعال دیگری در فروشگاه نیست", "پلن تازه بسازید یا یکی از پلن‌های خاموش را روشن کنید.", FIX_PLANS,
)
ONLY_IN_CATEGORY = NoOtherPlan(
    "در دستهٔ این پلن، پلن فعال دیگری نیست", "پلن تازه‌ای در همین دسته بسازید یا پلنی را به این دسته ببرید.", FIX_PLANS,
)
CATEGORY_CLOSED = NoOtherPlan(
    "در دستهٔ این پلن، پلن فعال دیگری نیست",
    "با روشن کردن «تمدید از دسته‌های دیگر» پلن‌های دیگر هم می‌آیند. مشتری‌ها هم آن‌ها را هنگام تمدید می‌بینند.",
    FIX_SETTING,
)
NO_GROUPS = NoOtherPlan(
    "پلن‌های دسته‌های دیگر گروه مشخصی ندارند", "در ویرایش پلن، گروه پاسارگارد آن را انتخاب کنید.", FIX_PLANS,
)


async def why_no_other_plan(session: AsyncSession, *, current: Any | None, shop_id: int | None) -> NoOtherPlan:
    """The reason ``load_renewal_choices`` left a service with nothing but its own plan."""
    others = [
        plan for plan in await list_active_plans(session, include_trial=False, reseller_id=shop_id)
        if current is None or int(plan.id) != int(current.id)
    ]
    if not others:
        return ONLY_PLAN
    if allows_other_category(await get_all_settings(session, reseller_id=shop_id)):
        return NO_GROUPS
    return CATEGORY_CLOSED if any(plan_names_groups(plan) for plan in others) else ONLY_IN_CATEGORY


def fix_path(nothing: NoOtherPlan, authz: AuthzContext, *, shop_id: int | None, is_owner: bool) -> str:
    """The panel page that puts it right; "" for staff who may not open it."""
    if nothing.fix == FIX_SETTING and shop_id is None:
        return f"/settings{SETTING_QUERY}" if is_owner else ""
    if not can_shop(authz, FIX_PERMISSIONS[nothing.fix]):
        return ""
    return PLANS_PATH if nothing.fix == FIX_PLANS else f"/shop-settings{SETTING_QUERY}"
