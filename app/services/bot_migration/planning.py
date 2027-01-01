"""Decide what moves and what does not, before anything is written.

``build_plan`` is a pure function of the old bot's data, the panel as it is now and the operator's choices,
so the check shown to the operator and the import itself follow exactly the same rules. Whatever is not
certain (two owners for one panel user, a service the panel does not know) is reported, never guessed.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from app.services.bot_migration.panel_snapshot import PanelSnapshot
from app.services.bot_migration.plan_matching import PlanMatcher, PlannedPlan
from app.services.bot_migration.source_data import (
    MAX_MONEY,
    Issue,
    SourceData,
    SourceOrder,
    SourcePlan,
    SourceRepresentative,
    SourceService,
    SourceTopup,
    SourceUser,
    toman,
)
from app.services.date_display import format_date

Shop = int | None  # Telegram id of the representative who owns the shop; None = the main bot
_LIKELY_SHARE = 0.5
_PASARGUARD = "pasarguard"
# A Marzban entry may be this very panel, upgraded to PasarGuard later. Any other software never is, even when
# its users happen to have the same names.
_MAYBE_PASARGUARD = frozenset({_PASARGUARD, "marzban", ""})
_DEFAULT_PORTS = {"https": 443, "http": 80}


@dataclass(frozen=True, slots=True)
class Choices:
    """What the operator decides on the check page. ``panel_codes`` None = the likely panels."""

    panel_codes: frozenset[str] | None = None
    group_ids: tuple[int, ...] = ()
    gb_price: int = 0
    # Approve the moved representatives right after the import, without the owner opening each request.
    approve_representatives: bool = False


@dataclass(frozen=True, slots=True)
class PanelMatch:
    code: str
    name: str
    host: str
    services: int
    found: int
    selected: bool
    # The old bot reached this panel at the address this install uses.
    is_same_address: bool = False
    is_supported: bool = True

# Fixed text of the report.
BOT_LINKS = "لینک اشتراکشان روی دامنهٔ ربات قبلی است؛ بعد از انتقال، همان دامنه را در «تنظیمات › دامنه‌ها» وصل کنید"


@dataclass(frozen=True, slots=True)
class LinkedService:
    source: SourceService
    panel_user: dict[str, Any]
    shop: Shop
    link_ids: tuple[str, ...] = ()  # of every row that was this panel user, so no saved link is lost


@dataclass(slots=True)
class MigrationPlan:
    data: SourceData
    panels: list[PanelMatch]
    users: dict[int, SourceUser] = field(default_factory=dict)
    home_shop: dict[int, Shop] = field(default_factory=dict)
    memberships: dict[int, set[Shop]] = field(default_factory=dict)
    services: list[LinkedService] = field(default_factory=list)
    plans: list[PlannedPlan] = field(default_factory=list)
    # Source reference of every paid service -> position in ``plans``; None = the plan for moved services.
    service_plans: dict[str, int | None] = field(default_factory=dict)
    # Source reference of an order that names its plan -> position; None = that plan did not move. The rest take
    # the plan of their service.
    order_plans: dict[str, int | None] = field(default_factory=dict)
    orders: list[SourceOrder] = field(default_factory=list)
    topups: list[SourceTopup] = field(default_factory=list)
    balances: dict[tuple[int, Shop], int] = field(default_factory=dict)
    # Representatives who get a shop of their own once the owner approves them.
    representatives: list[SourceRepresentative] = field(default_factory=list)
    handover: dict[int, list[int]] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)
    needs_groups: bool = False
    approve_representatives: bool = False
    gb_price: int = 0

    def price_of(self, rep: SourceRepresentative) -> int:
        """The rate agreed in the old bot; the operator's rate for the ones without."""
        return rep.gb_price or self.gb_price

    def plan_of(self, order: SourceOrder) -> int | None:
        """Position of the plan an order bought; None = the plan for moved services."""
        return self.order_plans[order.ref] if order.ref in self.order_plans else self.service_plans.get(order.service_ref or "")

    @property
    def blockers(self) -> list[str]:
        """What the operator still has to answer before the import may start."""
        found = []
        if any(self.price_of(rep) <= 0 for rep in self.representatives):
            found.append("قیمت هر گیگ نماینده را وارد کنید.")
        if self.panels and not any(panel.is_supported for panel in self.panels):
            found.append("ربات قبلی هیچ پنل پاسارگاردی نداشت؛ فقط سرویس‌های پاسارگارد منتقل می‌شوند.")
        elif self.panels and not any(panel.selected for panel in self.panels):
            found.append("پنلی از ربات قبلی را انتخاب کنید که همین پنل پاسارگارد است.")
        return found


def _address(url: str) -> tuple[str, int]:
    """Host and port; ("", 0) for a text that is no address."""
    try:
        parts = urlsplit(url if "://" in url else f"https://{url}")
        return (parts.hostname or "").lower(), parts.port or _DEFAULT_PORTS.get(parts.scheme.lower(), 0)
    except ValueError:
        return "", 0


def _panels_at(own_url: str, addresses: dict[str, tuple[str, int]]) -> set[str]:
    """The panels at this address. The port decides between panels of one host; a changed port alone does not matter."""
    own = _address(own_url)
    if not own[0]:
        return set()
    exact = {code for code, address in addresses.items() if address == own}
    return exact or {code for code, address in addresses.items() if address[0] == own[0]}


def _likely_panels(kinds: dict[str, str], same_address: set[str], shares: dict[str, float]) -> set[str]:
    """The panels ticked for the operator: by address, else the only PasarGuard panel whose users are here.

    Two panels that fit equally well are left for the operator, because users with the same name on both would
    get each other's services.
    """
    if same_address:
        return same_address
    by_users = {code for code, share in shares.items() if kinds.get(code) == _PASARGUARD and share >= _LIKELY_SHARE}
    return by_users if len(by_users) == 1 else set()


def _panel_user(service: SourceService, panel: PanelSnapshot) -> dict[str, Any] | None:
    """The panel user of a service: the id counts only while it still carries the service's name."""
    if service.panel_user_id is not None:
        row = panel.by_id.get(service.panel_user_id)
        if row is not None and str(row.get("username") or "").lower() == service.username.lower():
            return row
    return panel.find(service.username)


def _match_panels(
    data: SourceData, panel: PanelSnapshot, panel_url: str, chosen: frozenset[str] | None
) -> list[PanelMatch]:
    names = {p.code: p.name for p in data.panels}
    kinds = {p.code: p.kind for p in data.panels}
    totals: Counter[str] = Counter()
    found: Counter[str] = Counter()
    for service in data.services:
        if not service.is_removed:
            totals[service.panel_code] += 1
            found[service.panel_code] += _panel_user(service, panel) is not None
    codes = dict.fromkeys([*names, *totals])
    supported = {code for code in codes if kinds.get(code, "") in _MAYBE_PASARGUARD}
    addresses = {p.code: _address(p.url) for p in data.panels if p.code in supported}
    same_address = _panels_at(panel_url, addresses)
    shares = {code: found[code] / totals[code] for code in supported if totals[code]}
    picked = _likely_panels(kinds, same_address, shares) if chosen is None else chosen & supported
    return [
        PanelMatch(
            code=code, name=names.get(code) or code or "بدون نام", host=addresses.get(code, ("", 0))[0],
            services=totals[code], found=found[code], selected=code in picked, is_same_address=code in same_address,
            is_supported=code in supported,
        )
        for code in codes
    ]


def _active_shops(data: SourceData) -> set[int]:
    """Representatives with a bot of their own; only they have customers."""
    return {tid for tid, rep in data.representatives.items() if rep.bot_username or rep.shop_balances}


def _collect_users(plan: MigrationPlan, shops: set[int]) -> None:
    """Everybody the old bot knows, plus owners and shop customers it lost the row of."""
    plan.users = dict(plan.data.users)
    extra = [(s.owner_id, s.shop_owner_id) for s in plan.data.services if not s.is_removed]
    extra += [(tid, rep.telegram_id) for rep in plan.data.representatives.values() for tid in rep.shop_balances]
    extra += [(tid, None) for tid in plan.data.representatives]
    for tid, shop in extra:
        plan.users.setdefault(tid, SourceUser(telegram_id=tid, shop_owner_id=shop if shop in shops else None))


def _check_referrers(plan: MigrationPlan) -> None:
    lost = sum(1 for user in plan.users.values() if user.referrer_id is not None and user.referrer_id not in plan.users)
    _report_many(plan, "lost_referrer", lost, "معرف این کاربر در ربات قبلی نبود؛ بدون معرف منتقل می‌شود")


def _link_services(plan: MigrationPlan, panel: PanelSnapshot, shops: set[int]) -> None:
    selected = {match.code for match in plan.panels if match.selected}
    names = {match.code: match.name for match in plan.panels}
    claims: defaultdict[int, list[SourceService]] = defaultdict(list)
    removed = merged = 0
    for service in plan.data.services:
        if service.is_removed:
            removed += 1
            continue
        if service.panel_code not in selected:
            plan.issues.append(Issue("other_panel", service.username, f"روی پنل «{names.get(service.panel_code, '')}» بود (کاربر {service.owner_id})"))
            continue
        row = _panel_user(service, panel)
        if row is None:
            plan.issues.append(Issue("not_on_panel", service.username, f"در پنل پیدا نشد (کاربر {service.owner_id})"))
            continue
        claims[int(row["id"])].append(service)
    for panel_id, claimed in claims.items():
        owners = {service.owner_id for service in claimed}
        if len(owners) > 1:
            listed = "، ".join(str(owner) for owner in sorted(owners))
            plan.issues.append(Issue("two_owners", claimed[0].username, f"در ربات قبلی به نام چند نفر ثبت بود: {listed}"))
            continue
        merged += len(claimed) - 1
        newest = max(claimed, key=lambda s: (s.created_at is not None, s.created_at.timestamp() if s.created_at else 0))
        shop = newest.shop_owner_id if newest.shop_owner_id in shops else None
        links = tuple(dict.fromkeys(service.link_id for service in claimed if service.link_id))
        plan.services.append(LinkedService(newest, panel.by_id[panel_id], shop, links))
    own_links = {p.code for p in plan.data.panels if p.has_bot_links}
    _report_many(plan, "bot_links", sum(1 for link in plan.services if link.link_ids and link.source.panel_code in own_links), BOT_LINKS)
    _report_many(plan, "removed_services", removed, "در ربات قبلی حذف شده بود؛ فقط سابقهٔ خریدش می‌آید")
    _report_many(plan, "merged_services", merged, "چند ردیف برای یک کاربر پنل بود؛ جدیدترین ردیف سرویس شد")


def _report_many(plan: MigrationPlan, kind: str, count: int, detail: str) -> None:
    if count > 0:
        plan.issues.append(Issue(kind, str(count), detail, count))


def _history(plan: MigrationPlan, shops: set[int]) -> None:
    def keep(rows: Iterable[Any]) -> list[Any]:
        kept = []
        for row in rows:
            if row.owner_id in plan.users:
                row.shop_owner_id = row.shop_owner_id if row.shop_owner_id in shops else None
                kept.append(row)
        # Newer rows get higher ids, as if they had happened here.
        return sorted(kept, key=lambda r: r.at.timestamp() if r.at else 0.0)

    plan.orders, plan.topups = keep(plan.data.orders), keep(plan.data.topups)
    lost = len(plan.data.orders) + len(plan.data.topups) - len(plan.orders) - len(plan.topups)
    _report_many(plan, "orphan_history", lost, "خرید یا پرداخت کسی که دیگر در فهرست کاربران ربات قبلی نبود")


def _add_balance(plan: MigrationPlan, tid: int, shop: Shop, amount: int, *, may_owe: bool) -> None:
    if amount == 0:
        return
    if abs(amount) > MAX_MONEY:
        plan.issues.append(Issue("bad_balance", str(tid), f"موجودی {toman(amount)} از سقف مجاز بیشتر است و منتقل نمی‌شود"))
    elif amount < 0 and not may_owe:
        plan.issues.append(Issue("negative_balance", str(tid), f"موجودی منفی بود ({toman(amount)}) و صفر ثبت می‌شود"))
    else:
        plan.balances[(tid, shop)] = amount


def _balances(plan: MigrationPlan, representatives: set[int]) -> None:
    for tid, user in plan.data.users.items():
        _add_balance(plan, tid, None, user.balance, may_owe=tid in representatives)
    for rep in plan.data.representatives.values():
        for tid, amount in rep.shop_balances.items():
            _add_balance(plan, tid, rep.telegram_id, amount, may_owe=False)


def _shops_of_users(plan: MigrationPlan, shops: set[int]) -> None:
    """Which bots each person used. The old bot only remembers the last one, so purchases and wallets count too."""
    used: defaultdict[int, set[Shop]] = defaultdict(set)
    for link in plan.services:
        used[link.source.owner_id].add(link.shop)
    for row in [*plan.orders, *plan.topups]:
        used[row.owner_id].add(row.shop_owner_id)
    for tid, shop in plan.balances:
        used[tid].add(shop)
    for tid, user in plan.users.items():
        came_from = user.shop_owner_id if user.shop_owner_id in shops and user.shop_owner_id != tid else None
        is_representative = tid in plan.data.representatives
        plan.home_shop[tid] = None if is_representative or None in used[tid] else came_from
        plan.memberships[tid] = {shop for shop in used[tid] | {came_from, plan.home_shop[tid]} if shop != tid}


def _plan_groups(source: SourcePlan, panel_groups: dict[str, list[int]], known: dict[int, str]) -> tuple[int, ...]:
    """The plan's own groups, else those of a panel it was sold on; never a group this panel lacks."""
    codes = [code for code in sorted(panel_groups) if source.panel_codes is None or code in source.panel_codes]
    candidates = [source.group_ids, *(panel_groups[code] for code in codes)]
    return next((tuple(ids) for ids in candidates if ids and all(gid in known for gid in ids)), ())


def _why_off(source: SourcePlan, groups: tuple[int, ...]) -> tuple[str, str] | None:
    """(report kind, reason) of a plan that was on sale and cannot be here."""
    if source.is_for_representatives:
        return "rep_products", "ویژهٔ نماینده‌ها بود؛ غیرفعال منتقل می‌شود و قیمت نماینده در پلن نمایندگی است"
    if source.resets_volume:
        return "plan_resets", "حجمش دوره‌ای ریست می‌شد؛ غیرفعال منتقل می‌شود تا خودتان تنظیمش کنید"
    if source.off_reason:
        return "plan_off", f"{source.off_reason}؛ غیرفعال منتقل می‌شود"
    if not groups or source.price <= 0:
        return "plan_off", "گروه پنل یا قیمت ندارد؛ غیرفعال منتقل می‌شود"
    return None


def _plans(plan: MigrationPlan, panel: PanelSnapshot, fallback: tuple[int, ...]) -> None:
    selected = {match.code for match in plan.panels if match.selected}
    panel_groups = {p.code: p.group_ids for p in plan.data.panels if p.code in selected}
    usable_fallback = tuple(gid for gid in fallback if gid in panel.groups)
    for source in plan.data.plans:
        if source.panel_codes is not None and not source.panel_codes & selected:
            plan.issues.append(Issue("plan_other_panel", source.name, "پلن پنل دیگری بود و منتقل نمی‌شود"))
            continue
        groups = _plan_groups(source, panel_groups, panel.groups)
        if not groups:
            plan.needs_groups = True
            groups = usable_fallback
        why_off = _why_off(source, groups)
        if why_off and source.is_active:
            plan.issues.append(Issue(why_off[0], source.name, why_off[1]))
        if len(source.categories) > 1:
            plan.issues.append(Issue("plan_categories", source.name, f"در چند دسته بود ({'، '.join(source.categories)})؛ در دستهٔ اول می‌آید"))
        plan.plans.append(PlannedPlan(source, groups, source.is_active and why_off is None))


def _plans_of_services(plan: MigrationPlan) -> None:
    matcher = PlanMatcher(plan.plans)
    # Removed services count too: their old purchases still name a plan.
    plan.service_plans = {
        service.ref: matcher.find(service) for service in plan.data.services if not service.is_trial
    }
    sold_as = {service.ref: service.plan_code for service in plan.data.services}
    for order in plan.orders:
        position = matcher.by_code(order.plan_code)
        # A plan that did not move may still be found by the terms of a service sold under the same code.
        if position is not None or (order.plan_code and sold_as.get(order.service_ref or "") != order.plan_code):
            plan.order_plans[order.ref] = position
    linked = [link.source for link in plan.services if not link.source.is_trial]
    without = sum(1 for service in linked if plan.service_plans[service.ref] is None)
    _report_many(plan, "no_plan", without, "پلنش معلوم نبود یا دیگر وجود نداشت؛ به پلن غیرفعال «منتقل‌شده» وصل می‌شود")


def _suggested_price(representatives: Iterable[SourceRepresentative]) -> int:
    prices = Counter(rep.gb_price for rep in representatives if rep.gb_price > 0)
    return prices.most_common(1)[0][0] if prices else 0


def _representatives(plan: MigrationPlan, choices: Choices, panel: PanelSnapshot) -> None:
    selected = {match.code for match in plan.panels if match.selected}
    plan.approve_representatives = choices.approve_representatives
    for tid, rep in plan.data.representatives.items():
        if rep.lacks_wallets:
            plan.issues.append(Issue(
                "shop_balances_missing", f"@{rep.bot_username or tid}",
                "موجودی مشتری‌های ربات این نماینده در فایل نبود؛ بکاپ ربات او را در همین صفحه بدهید"))
        if rep.panel_admins:
            admins = "، ".join(rep.panel_admins)
            plan.issues.append(Issue("rep_has_admin", str(tid), f"ادمین پاسارگارد دارد ({admins})؛ از «اعطای نماینده به ادمین موجود» وصلش کنید"))
            continue
        plan.representatives.append(rep)
        if rep.hold_reason:
            plan.issues.append(Issue("rep_on_hold", str(tid), f"{rep.hold_reason}؛ خودکار تأیید نمی‌شود"))
        elif rep.expires_at is not None:
            plan.issues.append(Issue(
                "rep_expiry", str(tid), f"نمایندگی‌اش تا {format_date(rep.expires_at)} بود؛ نمایندهٔ حجمی اینجا تاریخ پایان ندارد"))
        plan.handover[tid] = [
            panel_id for code, panel_id in rep.panel_users if code in selected and panel_id in panel.by_id
        ]
    for link in plan.services:
        if link.shop in plan.handover:
            plan.handover[link.shop].append(int(link.panel_user["id"]))
    plan.handover = {tid: sorted(set(ids)) for tid, ids in plan.handover.items() if ids}
    plan.gb_price = choices.gb_price or _suggested_price(plan.representatives)


def build_plan(data: SourceData, panel: PanelSnapshot, choices: Choices, *, panel_url: str = "") -> MigrationPlan:
    shops = _active_shops(data)
    plan = MigrationPlan(data=data, panels=_match_panels(data, panel, panel_url, choices.panel_codes))
    plan.issues = list(data.issues)
    _collect_users(plan, shops)
    _check_referrers(plan)
    _link_services(plan, panel, shops)
    _history(plan, shops)
    _balances(plan, set(data.representatives))
    _shops_of_users(plan, shops)
    _plans(plan, panel, choices.group_ids)
    _plans_of_services(plan)
    _representatives(plan, choices, panel)
    return plan
