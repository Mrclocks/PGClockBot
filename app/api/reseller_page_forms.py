"""What the reseller pages share: reading their forms and going back to them."""

from __future__ import annotations

from urllib.parse import quote

from app.db.models import ResellerProfile
from app.services.miniapp_shop import PERMISSION as MINIAPP_PERMISSION
from app.services.miniapp_shop import (
    STATE_NO_PERMISSION,
    STATE_OPEN,
    STATE_PLATFORM_OFF,
    STATE_SETUP,
    STATE_SHOP_OFF,
)
from app.services.resellers import (
    DEFAULT_FEATURE_PERMS,
    FEATURE_PERMS,
    has_perm,
    join_perms,
    normalize_feature_perms,
)


def _q(msg: str) -> str:
    return quote(str(msg), safe="")
# The shop's Mini App state as the platform owner reads it on the reseller page.
MINIAPP_STATUS_TEXT = {
    STATE_SETUP: "خاموش — راه‌اندازی ربات فروشگاه کامل نشده یا نماینده غیرفعال است",
    STATE_PLATFORM_OFF: "خاموش — «مینی‌اپ فروشگاه‌ها» در تنظیمات مینی‌اپ پلتفرم روشن نیست",
    STATE_NO_PERMISSION: "خاموش — دسترسی «مینی‌اپ فروشگاه برای مشتریان» در همین صفحه داده نشده است",
    STATE_SHOP_OFF: "خاموش — نماینده هنوز آن را در تنظیمات فروشگاه خود روشن نکرده است",
    STATE_OPEN: "فعال — مشتری‌ها از دکمهٔ «Open» ربات فروشگاه وارد می‌شوند",
}


def _shop_miniapp_may_open(profile: ResellerProfile) -> bool:
    """Whether the profile's own state lets its Mini App open (the platform and shop switches aside)."""
    return bool(profile.is_active and has_perm(profile, MINIAPP_PERMISSION))


def _feature_perms_from_form(form) -> str:
    selected = []
    for key, _ in FEATURE_PERMS:
        if form.get(f"perm_{key}"):
            selected.append(key)
    return normalize_feature_perms(join_perms(selected) or DEFAULT_FEATURE_PERMS)
