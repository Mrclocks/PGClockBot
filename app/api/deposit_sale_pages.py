"""«فروش دستی» on the deposit pages: pick a plan, find the account to renew, sell, and look a lost answer up.

The shop comes from the signed-in staff only. Everything needs ``deposits`` and the panel rights of the customer
screens. Rules live in ``app.services.hand_sale``.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import Callable, Mapping

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from qrcode.exceptions import DataOverflowError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import DepositRecord
from app.services import deposit_ledger as ledger
from app.services import hand_sale
from app.services.db_safe import rollback_quiet
from app.services.deposit_delivery import DENIED
from app.services.hand_sale import NEW, RENEW, AccountSale
from app.services.panel_accounts import PanelAccount, account_by_id, find_account, read_lookup
from app.services.qrcode_gen import make_shop_qr
from app.services.receipt_reject_reasons import reasons_shop
from app.services.staff_audit import actor_from_staff
from app.services.users import get_all_settings, on

logger = logging.getLogger(__name__)

PAGE = "/deposits"
SALE_FIELDS = ("sale", "plan_id", "account", "account_id")
REGISTER_ONLY = "none"
SALE_KINDS = {NEW: "اکانت تازه", RENEW: "تمدید اکانت"}
CHECK_ACCOUNT = "نام یا لینک اکانت را بنویسید و ذره‌بین کنارش را بزنید تا مطمئن شوید همان مشتری است"
LINK_UNREADABLE = "لینک اکانت از پنل خوانده نشد. کمی بعد صفحه را دوباره باز کنید."
ROW_ID_DIGITS = 9


def _row_id(raw: str | None) -> int | None:
    text = str(raw or "")
    return int(text) or None if text.isascii() and text.isdecimal() and len(text) <= ROW_ID_DIGITS else None


def read_sale(values: Mapping[str, str]) -> AccountSale | None:
    """The account the form asks for, or None when only the deposit is written down."""
    kind = values.get("sale") or REGISTER_ONLY
    if kind not in SALE_KINDS:
        return None
    plan_id = _row_id(values.get("plan_id"))
    if plan_id is None:
        raise ledger.DepositError(hand_sale.PICK_PLAN)
    account_id = _row_id(values.get("account_id"))
    if kind == RENEW and account_id is None:
        # A renewal without a checked account must never fall through to a new one.
        raise ledger.DepositError(CHECK_ACCOUNT)
    return AccountSale(plan_id, account_id if kind == RENEW else None)


async def _account_again(session: AsyncSession, shop_id: int | None, values: Mapping[str, str]) -> PanelAccount | None:
    """The checked account of a form that came back with an error."""
    account_id = _row_id(values.get("account_id"))
    if values.get("sale") != RENEW or account_id is None:
        return None
    try:
        return await account_by_id(session, shop_id, account_id)
    except ValueError:
        logger.debug("hand sale: the chosen account is not available", exc_info=True)
        return None


async def sale_context(
    session: AsyncSession, staff: dict, shop_id: int | None, values: Mapping[str, str]
) -> dict[str, object]:
    """The plans and kinds of sale this person may use; no kinds when there is nothing to sell."""
    kinds = {kind: label for kind, label in SALE_KINDS.items() if hand_sale.may_sell(staff, kind)}
    account = await _account_again(session, shop_id, values) if kinds else None
    plans = await hand_sale.sale_plans(session, staff) if kinds else []
    if not plans:
        kinds = {}
    chosen = values.get("sale") or next(iter(kinds), REGISTER_ONLY)
    return {
        "sale_kinds": kinds, "sale_plans": plans, "sale": chosen if chosen in kinds else REGISTER_ONLY,
        "sale_plan_id": _row_id(values.get("plan_id")), "sale_account_text": values.get("account") or "",
        "account": account,
    }


async def link_context(session: AsyncSession, staff: dict, record: DepositRecord) -> dict[str, object]:
    """The link and QR of a delivered sale; a silent panel leaves a note, never a broken page."""
    shop_id = int(record.shop_id) if record.shop_id else None
    try:
        link = await hand_sale.sale_link(session, staff, shop_id, record)
    except ValueError:
        return {"link_error": LINK_UNREADABLE}
    if not link:
        return {}
    ui = await get_all_settings(session, reseller_id=shop_id)
    return {"account_link": link, "account_qr": await _qr_data(link, ui) if on(ui.get("qr_enabled", "1")) else None}


async def _qr_data(link: str, ui: Mapping[str, str]) -> str | None:
    try:
        image = await asyncio.to_thread(make_shop_qr, link, ui, box_size=6)
    except (DataOverflowError, OSError, ValueError):
        logger.warning("hand sale QR not built", exc_info=True)
        return None
    return base64.b64encode(image.getvalue()).decode("ascii")


def _shop_of(staff: dict) -> int | None:
    try:
        return reasons_shop(staff)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None


def register_deposit_sale_pages(
    app: FastAPI,
    *,
    render: Callable[..., HTMLResponse],
    require_perm: Callable[[str], Callable[..., object]],
    get_db: Callable[..., object],
    record_page: Callable[..., object],
) -> None:
    require_use = require_perm(ledger.PERMISSION)

    @app.post(PAGE + "/account", response_class=HTMLResponse)
    async def deposit_account(
        request: Request, account: str = Form(""), staff: dict = Depends(require_use),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        """The fragment with the account behind a name or link; writes nothing."""
        shop_id = _shop_of(staff)
        try:
            if not hand_sale.may_sell(staff, RENEW):
                raise ledger.DepositError(DENIED)
            context: dict[str, object] = {"account": await find_account(session, shop_id, read_lookup(account))}
        except ValueError as exc:
            await rollback_quiet(session)
            context = {"account_error": str(exc)}
        return render(request, "_deposit_account.html", context | {"staff": staff})

    @app.post(PAGE + "/{record_id}/sell")
    async def deposit_sell(
        record_id: int, request: Request, staff: dict = Depends(require_use), session: AsyncSession = Depends(get_db)
    ):
        """Create or renew an account from a deposit that is already written down."""
        shop_id = _shop_of(staff)
        form = await request.form()
        values = {name: str(form.get(name) or "") for name in SALE_FIELDS}
        try:
            await ledger.get_record(session, shop_id, record_id)
            sale = read_sale(values)
            if sale is None:
                raise ledger.DepositError("نوع فروش را انتخاب کنید")
            await hand_sale.deliver_sale(
                session, staff, shop_id, record_id, sale, actor=actor_from_staff(staff, shop_id=shop_id)
            )
        except ValueError as exc:
            await rollback_quiet(session)
            return await record_page(request, session, staff, record_id, error=str(exc), values=values)
        return RedirectResponse(f"{PAGE}/{record_id}?ok=delivered", status_code=303)

    @app.post(PAGE + "/{record_id}/check")
    async def deposit_check_sale(
        record_id: int, request: Request, staff: dict = Depends(require_use), session: AsyncSession = Depends(get_db)
    ):
        """Look an unknown outcome up in the panel and close or reopen the delivery."""
        shop_id = _shop_of(staff)
        try:
            is_delivered = await hand_sale.check_sale(
                session, staff, shop_id, record_id, actor=actor_from_staff(staff, shop_id=shop_id)
            )
        except ValueError as exc:
            await rollback_quiet(session)
            return await record_page(request, session, staff, record_id, error=str(exc))
        return RedirectResponse(f"{PAGE}/{record_id}?ok={'delivered' if is_delivered else 'absent'}", status_code=303)
