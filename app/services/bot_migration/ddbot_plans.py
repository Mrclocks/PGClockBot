"""Read the panels and the products of ddbot."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.services.bot_migration.ddbot_ledger import days_of, text_of
from app.services.bot_migration.ddbot_money import Money, decimal_value
from app.services.bot_migration.mysql_dump import Row
from app.services.bot_migration.source_data import (
    SourceData,
    SourcePanel,
    SourcePlan,
    clean,
    group_ids,
    json_value,
    plan_title,
    toman,
    whole,
)
from app.services.numbers import to_fa_digits
from app.services.ssl_certs import normalize_domain

_Rows = Mapping[str, list[Row]]

_GROUP_KEYS = ("group_ids", "groups", "group_id", "group")
_MAX_DEPTH = 4  # of the JSON the groups of a service are looked for in
_MAX_CATEGORY_LEVELS = 10
_NAME_LIMIT = 128
_RANGES = (("حجم", "custom_traffic_min", "custom_traffic_max", "گیگ"), ("مدت", "custom_expiry_min", "custom_expiry_max", "روز"))


def _groups(config: Any, depth: int = 0) -> list[int]:
    """PasarGuard groups named anywhere in a service's settings; the software of the panel decides their place."""
    if not isinstance(config, dict) or depth > _MAX_DEPTH:
        return []
    for key in _GROUP_KEYS:
        value = config.get(key)
        ids = [item.get("id") if isinstance(item, dict) else item for item in value] if isinstance(value, list) else value
        found = group_ids(ids)
        if found:
            return found
    return next((found for value in config.values() if (found := _groups(value, depth + 1))), [])


def read_panels(rows: _Rows, data: SourceData) -> None:
    services: defaultdict[str, list[Row]] = defaultdict(list)
    for service in rows["service"]:
        services[clean(service.get("panel_id"))].append(service)
    for row in rows["panel"]:
        code, name = clean(row.get("id")), clean(row.get("server_name"), limit=_NAME_LIMIT)
        own = services[code]
        data.panels.append(SourcePanel(
            code=code, name=name or code, url=clean(row.get("server_url"), limit=500), kind=text_of(row, "type"),
            # With one service on the panel there is no doubt which groups its products used.
            group_ids=_groups(json_value(own[0].get("service_config"))) if len(own) == 1 else [],
        ))
        link = clean(row.get("subscription_url_override"), limit=500)
        if link and text_of(row, "type") in {"pasarguard", "marzban"}:
            host = normalize_domain(link.split("//")[-1].split("/")[0].split("@")[-1])
            data.report("link_domain", name or code, f"لینک اشتراک مشتری‌ها روی {host} بود؛ این دامنه را به همین پنل وصل نگه دارید")


@dataclass(frozen=True, slots=True)
class _Catalog:
    """What a product refers to, by id."""

    panels: dict[str, Row]
    services: dict[str, Row]
    categories: dict[str, Row]
    # What the group of ordinary customers saw; empty = everything.
    shown_panels: frozenset[str]
    shown_categories: frozenset[str]
    group_prices: dict[str, Row]


def _by_id(rows: list[Row]) -> dict[str, Row]:
    return {clean(row.get("id")): row for row in rows}


def _ids(raw: object) -> frozenset[str]:
    value = json_value(raw)
    return frozenset(clean(item) for item in value if isinstance(item, (int, str))) if isinstance(value, list) else frozenset()


def _catalog(rows: _Rows) -> _Catalog:
    default = next((row for row in rows["user_group"] if clean(row.get("is_default")) == "1"), {})
    return _Catalog(
        panels=_by_id(rows["panel"]), services=_by_id(rows["service"]), categories=_by_id(rows["product_category"]),
        shown_panels=_ids(default.get("panels")), shown_categories=_ids(default.get("product_categories")),
        group_prices={
            clean(row.get("product_id")): row for row in rows["user_group_product"]
            if default and clean(row.get("user_group_id")) == clean(default.get("id"))
        },
    )


def _category_path(row: Row, categories: Mapping[str, Row]) -> list[Row]:
    """The category of a product after the ones it is in; a circle in the old data ends the walk."""
    path: list[Row] = []
    found = categories.get(clean(row.get("product_category_id")))
    while found is not None and found not in path and len(path) < _MAX_CATEGORY_LEVELS:
        path.insert(0, found)
        found = categories.get(clean(found.get("parent_id")))
    return path


def _off_reason(row: Row, path: list[Row], catalog: _Catalog, *, is_exact_period: bool) -> str:
    """Why a product ordinary customers could buy must be looked at first; "" = nothing special."""
    panel_code = clean(row.get("server_id"))
    panel = catalog.panels.get(panel_code, {})
    path_ids = {clean(category.get("id")) for category in path}
    checks = (
        (not is_exact_period, "مدتش ساعتی بود و به روز کامل گرد شد"),
        (any(text_of(category, "type") == "renewal" for category in path), "فقط برای تمدید بود"),
        (any(text_of(category, "type") == "new_orders" for category in path), "فقط برای خرید تازه بود"),
        ("0" in {clean(panel.get("panel_enabled")), clean(panel.get("panel_visible"))}, "پنلش در ربات قبلی بسته بود"),
        (bool(catalog.shown_panels) and panel_code != "" and panel_code not in catalog.shown_panels, "پنلش برای گروه کاربری عادی باز نبود"),
        (bool(catalog.shown_categories) and not path_ids & catalog.shown_categories, "دسته‌اش برای گروه کاربری عادی باز نبود"),
    )
    return next((reason for applies, reason in checks if applies), "")


def _has_custom_size(row: Row) -> bool:
    return any(decimal_value(row.get(column)) > 0 for _, *columns, _ in _RANGES for column in columns)


def _report_custom_size(row: Row, name: str, money: Money, data: SourceData) -> None:
    """The buyer chose the size, so a fixed plan would sell the wrong thing."""
    prices = (("هر گیگ", "product_price"), ("هر روز", "product_expiry_price"))
    parts = [f"{title} {toman(price)}" for title, column in prices if (price := money.paid(row.get(column)))]
    for title, low, high, unit in _RANGES:
        if decimal_value(row.get(high)) > 0:
            bounds = [to_fa_digits(f"{decimal_value(row.get(column)).normalize():f}") for column in (low, high)]
            parts.append(f"{title} {bounds[0]} تا {bounds[1]} {unit}")
    data.report("custom_plan", name, f"حجم و مدتش را مشتری انتخاب می‌کرد ({'، '.join(parts)})؛ با «پلن دلخواه» دوباره بسازید")


def _in_shown_order(products: list[Row], catalog: _Catalog) -> list[tuple[list[Row], Row]]:
    """Every product with the path of its category, in the order the old bot listed them."""
    found = [(_category_path(row, catalog.categories), row) for row in products]
    return sorted(found, key=lambda item: (
        [whole(category.get("sort_order")) for category in item[0]], whole(item[1].get("sort_order")), whole(item[1].get("id")),
    ))


def read_plans(rows: _Rows, money: Money, data: SourceData) -> None:
    catalog = _catalog(rows)
    address_limits = 0
    for path, row in _in_shown_order(rows["product"], catalog):
        code = clean(row.get("id"), limit=64)
        gigabytes, (days, is_exact_period) = float(max(decimal_value(row.get("product_traffic")), 0)) or None, days_of(row)
        name = clean(row.get("product_name"), limit=_NAME_LIMIT) or plan_title(gigabytes, days)
        if _has_custom_size(row):
            _report_custom_size(row, name, money, data)
            continue
        title = " / ".join(text for category in path if (text := clean(category.get("name"))))[:_NAME_LIMIT]
        service = catalog.services.get(clean(row.get("service_id")), {})
        address_limits += whole(row.get("limit_ip")) > 0
        data.plans.append(SourcePlan(
            code=code, name=name, price=money.paid(catalog.group_prices.get(code, {}).get("price") or row.get("product_price")),
            duration_days=days, data_limit_gb=gigabytes, group_ids=_groups(json_value(service.get("service_config"))),
            panel_codes=frozenset({panel}) if (panel := clean(row.get("server_id"))) else None,
            categories=(title,) if title else (), is_active=clean(row.get("enabled")) != "0",
            off_reason=_off_reason(row, path, catalog, is_exact_period=is_exact_period),
            resets_volume=text_of(row, "data_limit_reset_strategy") not in {"", "no_reset"},
        ))
    data.report_many("address_limit", address_limits, "پلن سقف آی‌پی هم‌زمان داشت؛ پاسارگارد فقط سقف دستگاه دارد و این سقف منتقل نمی‌شود")
