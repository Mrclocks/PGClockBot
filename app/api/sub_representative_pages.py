"""«زیرمجموعه‌ها»: a representative's sub-representatives, their volume, login and Telegram link.

The owner opens the same card for any sub-representative from «نمایندگان». Scope is checked in
``representative_desk`` for every action; the forms carry no parent, level or shop.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Path, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import representative_desk as desk
from app.services.account_hold_actions import may_hold_shops, shop_hold_rows
from app.services.child_application_desk import own_waiting_count
from app.services.child_packages import active_packages
from app.services.db_safe import rollback_quiet
from app.services.delete_reason import extract_delete_reason
from app.services.formatting import format_number
from app.services.list_query import normalize_search_q
from app.services.notifications import actor_label_from_staff
from app.services.numbers import parse_bounded_int
from app.services.owner_telegram_link import OwnerLinkError
from app.services.platform_identity import is_explicit_owner_staff
from app.services.principal_child_provisioning import (
    ChildProvisionError,
    Level2ProvisionRequest,
    provision_level2_child,
)
from app.services.principal_l2_lifecycle import PrincipalLifecycleError
from app.services.representative_group_roles import PICK_ONE, GroupError
from app.services.representative_groups import GroupAccess
from app.services.representative_login import LINK_MINUTES, login_card
from app.services.representative_rights import staff_may_create_children
from app.services.representative_shares import ShareError
from app.services.shop_closing import with_note
from app.services.users_page import parse_page

logger = logging.getLogger(__name__)

LIST_URL = "/resellers"
BASE_URL = "/resellers/children"
CARD_URL = BASE_URL + "/{principal_id}"
ID_MAX = 2**31 - 1
# The service sets the real ceilings; this only keeps absurd input away from it.
NUMBER_MAX = 10**9
REASON_MAX = 300

BAD_NUMBER = "حجم، تعداد کاربر و زمان باید عدد صحیح باشند"
FAILED = "انجام نشد؛ چند لحظه بعد دوباره تلاش کنید"
SAVED = "حجم و تعداد کاربر ذخیره شد"
GROUPS_SAVED = "گروه‌ها ذخیره شد: {names}. سرویس‌های قبلی مشتریان در گروه خودشان می‌مانند"
BROKEN_PLANS = "؛ {count} پلن فعال این فروشگاه به گروه دیگری وصل است و خرید تازه از آن تحویل نمی‌شود، گروه آن‌ها را عوض کنید"
PERMISSIONS_SAVED = "دسترسی‌ها ذخیره شد"
RENEWED = "زیرمجموعه تمدید شد"
END_SAVED = "زمان ذخیره شد"
TAKEN_BACK = "حجم فروخته‌نشده به شما برگشت"
APPLYING = "؛ پاسارگارد هنوز تأیید نکرده و خودکار تکرار می‌شود"
PENDING = "پاسخ پاسارگارد نرسید؛ ساخت خودکار کامل می‌شود و تا آن زمان ورود کار نمی‌کند"
REMOVED = "زیرمجموعه حذف شد"
TURNED_ON = "زیرمجموعه فعال شد؛ اگر رمز پاسارگارد لازم دارد «رمز تازه» بسازید"
TURNED_OFF = "زیرمجموعه غیرفعال شد و ورودش بسته شد؛ سرویس مشتریانش وصل می‌ماند"

_EXPECTED = (ChildProvisionError, PrincipalLifecycleError, ShareError, OwnerLinkError, ValueError)
_FORBIDDEN_CODES = frozenset({
    "unauthenticated", "forbidden", "not_level1", "owner_creates_l1_only", "inactive_or_missing_principal",
    "not_found", "out_of_scope", "cannot_manage_self", "cannot_manage_owner", "not_level2", "invalid_id",
    "pg_capability_denied",
})


def _back(*, ok: str = "", err: str = "") -> RedirectResponse:
    return RedirectResponse(f"{LIST_URL}?{'err' if err else 'ok'}={quote(err or ok, safe='')}", status_code=303)


def _message(exc: Exception) -> str:
    """The safe text of an expected refusal; a refusal about scope is a plain 403."""
    if getattr(exc, "code", None) in _FORBIDDEN_CODES:
        raise HTTPException(status_code=403, detail="forbidden") from exc
    return str(getattr(exc, "message", "") or exc)


def _number(form: Mapping[str, Any], name: str) -> int:
    raw = str(form.get(name) or "").strip()
    if not raw:
        return 0
    try:
        return parse_bounded_int(raw, 0, NUMBER_MAX)
    except ValueError:
        raise ShareError(BAD_NUMBER) from None


def _expected_amount(form: Mapping[str, Any], package_id: int | None = None) -> int | None:
    """The price the form showed, for the chosen package or the typed volume; None for a form that showed none."""
    name = f"expected_{package_id}" if package_id else "expected_amount"
    return _number(form, name) if form.get(name) else None


def _groups(form: Any) -> tuple[int, ...]:
    """The ticked groups; the marker tells a form that showed none from one with every box empty."""
    if not form.get("groups_shown"):
        return ()
    ids = tuple(sorted({_number({"group": raw}, "group") for raw in form.getlist("group")}))
    if not ids:
        raise GroupError(PICK_ONE)
    return ids


async def _group_access(work: Awaitable[GroupAccess]) -> tuple[GroupAccess | None, str]:
    """The groups to choose from, or why they are not known now; the form works without them."""
    try:
        return await work, ""
    except (ShareError, PrincipalLifecycleError) as exc:
        logger.info("groups for a sub-representative unknown", exc_info=True)
        return None, str(exc)


async def children_page(request: Request, session: AsyncSession, staff: dict[str, Any], *, render: Callable) -> Response:
    """The list for a level-1 representative (``GET /resellers``)."""
    params = request.query_params
    query = normalize_search_q(params.get("q"))
    listing = await desk.children_page(
        session, staff, search=query, sort=str(params.get("sort") or ""), page=parse_page(params.get("page"))
    )
    return render(request, "sub_representatives.html", {
        "staff": staff,
        "children": listing.cards,
        "pager": listing.pager,
        "sort": listing.sort,
        "q": query,
        "package": await desk.own_package_of(session, staff),
        "creation": await desk.own_creation_state(session, staff),
        "waiting_requests": await own_waiting_count(session, staff),
        "is_prepaid": await desk.offer_for_new(session, staff) is not None,
        "can_hold_shops": may_hold_shops(staff),
        "shop_holds": await shop_hold_rows(session, staff, [c.shop_id for c in listing.cards]),
        "flash_ok": request.query_params.get("ok"),
        "flash_err": request.query_params.get("err"),
    })


async def _login_page(
    request: Request, session: AsyncSession, staff: dict[str, Any], principal_id: int, login: tuple[str, str],
    *, render: Callable, note: str = "",
) -> Response:
    """Show the new login once; nothing here is stored in the browser or a proxy."""
    response = render(request, "sub_representative_login.html", {
        "staff": staff, "login": await login_card(session, staff, principal_id, login), "link_minutes": LINK_MINUTES,
        "note": note,
    })
    response.headers["Cache-Control"] = "no-store"
    return response


async def _guarded(session: AsyncSession, work: Awaitable[Response], *, what: str) -> Response:
    try:
        return await work
    except _EXPECTED as exc:
        await rollback_quiet(session)
        return _back(err=_message(exc))
    except HTTPException:
        raise
    except Exception:
        logger.exception("sub-representative %s failed", what)
        await rollback_quiet(session)
        return _back(err=FAILED)


async def _room_text(session: AsyncSession, card: desk.ChildCard, family: Any) -> tuple[Any, str]:
    """What could be given at most, or why it is not known now; the form works without it."""
    try:
        return await desk.room_for(session, family.parent_shop_id, except_child=family.child_admin), ""
    except (ShareError, PrincipalLifecycleError) as exc:
        logger.info("room of sub-representative shop=%s unknown", card.shop_id, exc_info=True)
        return None, str(exc)


def register_sub_representative_pages(app: FastAPI, *, render: Callable, require_staff: Callable, get_db: Callable) -> None:
    _register_creation(app, render=render, require_staff=require_staff, get_db=get_db)
    _register_card(app, render=render, require_staff=require_staff, get_db=get_db)
    _register_access(app, require_staff=require_staff, get_db=get_db)
    _register_actions(app, require_staff=require_staff, get_db=get_db)
    _register_lifecycle(app, render=render, require_staff=require_staff, get_db=get_db)


def _register_creation(app: FastAPI, *, render: Callable, require_staff: Callable, get_db: Callable) -> None:
    @app.get("/resellers/children-pricing")
    async def retired_child_pricing(_staff: dict = Depends(require_staff)) -> RedirectResponse:
        """Price lists for sub-representatives are gone; old bookmarks land on the list."""
        return RedirectResponse(LIST_URL, status_code=303)

    @app.get(BASE_URL + "/new", response_class=HTMLResponse)
    async def new_sub_representative(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)
    ) -> Response:
        if not staff_may_create_children(staff):
            raise HTTPException(status_code=403, detail="forbidden")
        package = await desk.own_package_of(session, staff)
        groups, groups_error = await _group_access(desk.groups_for_new(session, staff))
        return render(request, "_sub_representative_new.html", {
            "staff": staff, "package": package, "idempotency_key": secrets.token_hex(16),
            "groups": groups, "groups_error": groups_error, "offer": await desk.offer_for_new(session, staff),
            "plans": await active_packages(session, staff),
        })

    @app.post(BASE_URL)
    async def create_sub_representative(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)
    ) -> Response:
        form = await request.form()

        async def create() -> Response:
            package_id = _number(form, "package_id") or None
            result = await provision_level2_child(session, staff, Level2ProvisionRequest(
                pg_username=str(form.get("username") or ""), idempotency_key=str(form.get("idempotency_key") or ""),
                gb=_number(form, "gb"), users=_number(form, "users"), pg_password=str(form.get("password") or ""),
                group_ids=() if package_id else _groups(form), package_id=package_id,
                expected_amount=_expected_amount(form, package_id),
            ))
            if not result.created:
                return _back(ok="این زیرمجموعه قبلاً ساخته شده است؛ برای دیدن رمز، «رمز تازه» بسازید")
            return await _login_page(
                request, session, staff, int(result.principal.id), (result.pg_username, result.password),
                render=render, note=PENDING if result.pending else "",
            )

        return await _guarded(session, create(), what="creation")


def _register_card(app: FastAPI, *, render: Callable, require_staff: Callable, get_db: Callable) -> None:
    @app.get(CARD_URL, response_class=HTMLResponse)
    async def sub_representative_card(
        request: Request, principal_id: int = Path(gt=0, le=ID_MAX), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        try:
            family = await desk.managed_family(session, staff, principal_id)
            card = await desk.child_card(session, family)
        except (PrincipalLifecycleError, ShareError) as exc:
            raise HTTPException(status_code=404, detail=_message(exc)) from exc
        room, room_error = await _room_text(session, card, family)
        try:
            offer = await desk.offer_for(session, staff, family)
        except ShareError as exc:
            offer, room_error = None, room_error or str(exc)
        groups, groups_error = await _group_access(desk.groups_of(session, family))
        plans = await desk.packages_for(session, family, card.package_id)
        return render(request, "_sub_representative_card.html", {
            "plan_prices": {plan.id: desk.renewal_price(offer, card, plan) for plan in plans} if offer else {},
            "staff": staff, "child": card, "room": room, "room_error": room_error,
            "groups": groups, "groups_error": groups_error, "offer": offer,
            "permissions": await desk.permissions_of(session, family), "remove_effect": desk.REMOVE_EFFECT,
            "plans": plans, "renew_effect": desk.RENEW_EFFECT,
            "wallet": "کیف پول نمایندهٔ بالادست" if is_explicit_owner_staff(staff) else "کیف پول شما",
        })


def _register_access(app: FastAPI, *, require_staff: Callable, get_db: Callable) -> None:
    """What a sub-representative may reach: groups on the panel, sections here."""

    @app.post(CARD_URL + "/groups")
    async def save_groups(
        request: Request, principal_id: int = Path(gt=0, le=ID_MAX), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        form = await request.form()

        async def save() -> Response:
            done = await desk.change_groups(session, staff, principal_id, _groups(form))
            broken = BROKEN_PLANS.format(count=format_number(done.broken_plans)) if done.broken_plans else ""
            return _back(ok=GROUPS_SAVED.format(names=done.names) + broken)

        return await _guarded(session, save(), what="groups")

    @app.post(CARD_URL + "/permissions")
    async def save_permissions(
        request: Request, principal_id: int = Path(gt=0, le=ID_MAX), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        form = await request.form()

        async def save() -> Response:
            keys = [name.removeprefix("perm_") for name in form if name.startswith("perm_")]
            await desk.change_permissions(session, staff, principal_id, keys)
            return _back(ok=PERMISSIONS_SAVED)

        return await _guarded(session, save(), what="permissions")


def _register_actions(app: FastAPI, *, require_staff: Callable, get_db: Callable) -> None:
    @app.post(CARD_URL + "/share")
    async def save_share(
        request: Request, principal_id: int = Path(gt=0, le=ID_MAX), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        form = await request.form()

        async def save() -> Response:
            result = await desk.change_share(
                session, staff, principal_id, gb=_number(form, "gb"), users=_number(form, "users"),
                expected_amount=_expected_amount(form),
                period_gb=_number(form, "period_gb") if "period_gb" in form else None,
            )
            return _back(ok=SAVED if result.applied else SAVED + APPLYING)

        return await _guarded(session, save(), what="share")

    @app.post(CARD_URL + "/renew")
    async def renew(
        request: Request, principal_id: int = Path(gt=0, le=ID_MAX), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        form = await request.form()

        async def start() -> Response:
            package_id = _number(form, "package_id")
            done = await desk.renew(
                session, staff, principal_id, package_id=package_id, generation=_number(form, "generation"),
                expected_amount=_expected_amount(form, package_id),
            )
            return _back(ok=RENEWED if done.applied else RENEWED + APPLYING)

        return await _guarded(session, start(), what="renewal")

    @app.post(CARD_URL + "/end")
    async def save_end(
        request: Request, principal_id: int = Path(gt=0, le=ID_MAX), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        form = await request.form()

        async def save() -> Response:
            await desk.change_end(session, staff, principal_id, _number(form, "days") if form.get("days") else None)
            return _back(ok=END_SAVED)

        return await _guarded(session, save(), what="end")

    @app.post(CARD_URL + "/take-back")
    async def take_back(
        principal_id: int = Path(gt=0, le=ID_MAX), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        async def take() -> Response:
            result = await desk.take_back(session, staff, principal_id)
            return _back(ok=TAKEN_BACK if result.applied else TAKEN_BACK + APPLYING)

        return await _guarded(session, take(), what="take-back")


def _register_lifecycle(app: FastAPI, *, render: Callable, require_staff: Callable, get_db: Callable) -> None:
    @app.post(CARD_URL + "/login")
    async def new_login(
        request: Request, principal_id: int = Path(gt=0, le=ID_MAX), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        async def renew() -> Response:
            login = await desk.new_login(session, staff, principal_id)
            return await _login_page(request, session, staff, principal_id, login, render=render)

        return await _guarded(session, renew(), what="login")

    @app.post(CARD_URL + "/delete")
    async def remove(
        request: Request, principal_id: int = Path(gt=0, le=ID_MAX), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        reason = extract_delete_reason(await request.form())[:REASON_MAX]

        async def delete() -> Response:
            moved = await desk.remove_child(
                session, staff, principal_id, reason=reason, actor=actor_label_from_staff(staff),
            )
            return _back(ok=with_note(REMOVED, moved))

        return await _guarded(session, delete(), what="removal")

    @app.post(CARD_URL + "/{state}")
    async def switch(
        state: str, principal_id: int = Path(gt=0, le=ID_MAX), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        if state not in ("enable", "disable"):
            raise HTTPException(status_code=404)

        async def turn() -> Response:
            later = await desk.switch_child(session, staff, principal_id, on=state == "enable")
            return _back(ok=TURNED_ON if state == "enable" else later or TURNED_OFF)

        return await _guarded(session, turn(), what="switch")
