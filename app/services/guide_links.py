"""Which guide page belongs to which panel page: the one source of «راهنمای این صفحه» at the end of every page."""

from __future__ import annotations

from app.services.guide_catalog import TOPICS

# The longest matching path prefix wins.
_PATHS: dict[str, str] = {
    "/home": "home",
    "/restore-review": "backup",
    "/inbox": "inbox",
    "/dashboard": "bot-dashboard",
    "/users": "users",
    "/services/held": "held-services",
    "/service-shop-review": "shop-isolation",
    "/tickets": "tickets",
    "/outage-reports": "outage-reports",
    "/finance": "finance",
    "/finance/payg": "payg",
    "/finance/packages": "reseller-plans",
    "/payg": "payg",
    "/reservations": "customer-services",
    "/emergency": "customer-services",
    "/deposits": "deposits",
    "/trust": "trust",
    "/receipt-reasons": "trust",
    "/receipt-verifier": "finance",
    "/store": "store",
    "/plans": "plans",
    "/trial-users": "trial-users",
    "/broadcast": "broadcast",
    "/campaigns": "broadcast",
    "/channels": "channels",
    "/marketing": "loyalty",
    "/loyalty": "loyalty",
    "/referral-gifts": "referral",
    "/cashback": "cashback",
    "/catalog-discounts": "discounts",
    "/discount-rules": "auto-discounts",
    "/coupons": "auto-discounts",
    "/random-discounts": "random-discounts",
    "/gift-codes": "gift-codes",
    "/funnel": "funnel",
    "/resellers": "resellers",
    "/resellers/applications": "reseller-applications",
    "/my-representatives": "resellers",
    "/my-subscription": "for-resellers",
    "/my-finance": "for-resellers",
    "/my-share": "for-resellers",
    "/panel-settings": "settings-panel",
    "/settings": "settings-bot",
    "/shop-settings": "settings-bot",
    "/settings/assistant": "assistant",
    "/settings/proxy": "proxy",
    "/message-variables": "message-variables",
    "/faq": "faq",
    "/security": "security",
    "/tools": "tools",
    "/tools/retrial": "trial-users",
    "/service-cleanup": "service-cleanup",
    "/connection-status": "connection-status",
    "/staff-actions": "staff-actions",
    "/pg": "pg-overview",
    "/pg/users": "pg-users",
    "/pg/nodes": "pg-nodes",
    "/pg/groups": "pg-groups",
    "/pg/hosts": "pg-hosts",
    "/pg/templates": "pg-templates",
    "/pg/inbounds": "pg-inbounds",
    "/pg/admins": "pg-admins",
    "/pg/roles": "pg-roles",
}

# Pages that change with ``?tab=``: (path, tab) -> topic.
_SETTINGS_TABS: dict[str, str] = {
    "menu": "bot-menu",
    "buttons": "bot-menu",
    "colors": "bot-menu",
    "screens": "bot-menu",
    "messages": "message-variables",
    "miniapp": "miniapp",
    "notifications": "telegram-alerts",
    "daily_report": "telegram-alerts",
    "notify_bot": "telegram-alerts",
    "payment": "payment-gateways",
    "limits": "customer-rules",
    "forcejoin": "customer-rules",
    "links": "faq",
    "customer": "faq",
    "delivery": "delivery",
    "naming": "delivery",
    "qr": "delivery",
    "guides": "delivery",
    "service_actions": "customer-services",
    "service_cancel": "customer-services",
    "customer_services": "customer-services",
    "service_import": "service-import",
    "customer_alerts": "customer-alerts",
    "bot": "bot-connection",
    "system": "settings-panel",
    "general": "settings-panel",
    "panel": "settings-panel",
    "pwa": "appearance",
    "ssl": "domains",
    "backup": "backup",
    "restore": "backup",
    "update": "update",
    "order_cleanup": "tools",
    "cleanup": "tools",
    "supports": "tickets",
    "referral": "referral",
}
_TABS: dict[tuple[str, str], str] = {
    **{(path, tab): topic for path in ("/settings", "/shop-settings") for tab, topic in _SETTINGS_TABS.items()},
    ("/plans", "resellers"): "reseller-plans",
    ("/finance", "delivery"): "delivery-failed",
    ("/finance", "payg"): "payg",
    ("/loyalty", "referral"): "referral",
}


def guide_topic_id(path: str, tab: str = "") -> str | None:
    """Topic of the panel page at ``path`` (and its open tab); None for a page without a guide."""
    path = "/" + (path or "").strip("/")
    if tab and (path, tab) in _TABS:
        return _TABS[path, tab]
    while path != "/":
        if path in _PATHS:
            return _PATHS[path]
        path = path.rsplit("/", 1)[0] or "/"
    return None


assert set(_PATHS.values()) | set(_TABS.values()) <= set(TOPICS), "guide_links names an unknown topic"
