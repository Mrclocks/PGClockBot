"""«واریزها» pages: look a bank deposit up, write down a hand sale's deposit, and the list of used deposits.

The shop comes from the signed-in staff only. Looking up and registering need ``deposits``; accepting a used
deposit also needs ``deposit_override``. Rules live in ``app.services.deposit_ledger``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile

from app.api.deposit_sale_pages import SALE_FIELDS, read_sale, sale_context
from app.services import deposit_ledger as ledger
from app.services import hand_sale
from app.services.authz import authz_from_staff, can_shop
from app.services.db_safe import rollback_quiet
from app.services.deposit_matching import (
    SOURCE_BOT,
    SOURCE_MANUAL,
    STATUS_RELEASED,
    DepositEvidence,
    ReceiptMarks,
    find_matches,
)
from app.services.deposit_text import (
    TEXT_MAX,
    paid_on_text,
    parse_amount,
    parse_card_last4,
    parse_paid_on,
    parse_tracking,
    read_deposit_text,
)
from app.services.list_query import build_list_pager, normalize_search_q, parse_list_page
from app.services.receipt_fingerprints import MAX_RECEIPT_BYTES, marks_of_upload
from app.services.receipt_reject_reasons import reasons_shop
from app.services.shop_manual_adjust import new_request_key, parse_reason, parse_request_key
from app.services.staff_audit import actor_from_staff

logger = logging.getLogger(__name__)

PAGE = "/deposits"
SEARCH_MAX = 64
# Far past any real list; a larger number would not fit the query's offset.
PAGE_MAX = 100_000
FILTERS = {SOURCE_MANUAL: "ثبت دستی", SOURCE_BOT: "ربات", STATUS_RELEASED: "آزادشده"}
IMAGE_TOO_LARGE = "حجم تصویر بیشتر از ۸ مگابایت است"
IMAGE_UNREADABLE = "این فایل تصویر JPG، PNG یا WebP نیست"
# Fixed result messages; the address carries only the code, never text to show.
RESULTS = {
    "registered": "واریز ثبت شد و دیگر در ربات یا فروش دستی قابل استفاده نیست.",
    "released": "واریز آزاد شد و می‌تواند دوباره استفاده شود.",
    "delivered": "اکانت مشتری آماده شد.",
    "retry": "می‌توانید دوباره تحویل بدهید.",
    "absent": "در پنل انجام نشده بود؛ می‌توانید دوباره تحویل بدهید.",
    "saved": "اطلاعات رسید ذخیره شد.",
}
FIELDS = (
    "text", "amount", "tracking_number", "card_last4", "paid_on", "purpose", "customer_label", "note", *SALE_FIELDS,
)


@dataclass(slots=True)
class DepositForm:
    """What was typed, so a refused form comes back filled in."""

    values: dict[str, str] = field(default_factory=dict)
    photo: ReceiptMarks | None = None

    def evidence(self) -> DepositEvidence:
        """The checked facts; an empty field stays unknown."""
        amount = self.values.get("amount", "").strip()
        return DepositEvidence(
            amount=parse_amount(amount) if amount else None,
            tracking_number=parse_tracking(self.values.get("tracking_number")),
            card_last4=parse_card_last4(self.values.get("card_last4")),
            paid_on=parse_paid_on(self.values.get("paid_on")),
            photos=(self.photo,) if self.photo else (),
        )


def shop_of(staff: dict) -> int | None:
    try:
        return reasons_shop(staff)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None


def result_text(request: Request) -> str | None:
    return RESULTS.get(request.query_params.get("ok") or "")


def may_override(staff: dict) -> bool:
    return can_shop(authz_from_staff(staff), ledger.OVERRIDE_PERMISSION)


def typed_values(form: Mapping[str, object], names: tuple[str, ...] = FIELDS) -> dict[str, str]:
    return {name: str(form.get(name) or "")[:TEXT_MAX] for name in names if not isinstance(form.get(name), UploadFile)}


async def _photo_of(form: Mapping[str, object]) -> ReceiptMarks | None:
    upload = form.get("photo")
    if not isinstance(upload, UploadFile) or not upload.filename:
        return None
    data = await upload.read(MAX_RECEIPT_BYTES + 1)
    if len(data) > MAX_RECEIPT_BYTES:
        raise ledger.DepositError(IMAGE_TOO_LARGE)
    marks = await marks_of_upload(data) if data else None
    if marks is None:
        raise ledger.DepositError(IMAGE_UNREADABLE)
    return marks


async def _list_context(request: Request, session: AsyncSession, shop_id: int | None) -> dict[str, object]:
    params = request.query_params
    chosen = params.get("kind") if params.get("kind") in FILTERS else ""
    query = normalize_search_q(params.get("q"))[:SEARCH_MAX]
    page = min(parse_list_page(params.get("page")), PAGE_MAX)
    rows, total = await ledger.list_records(
        session, shop_id, source=chosen if chosen != STATUS_RELEASED else "",
        status=chosen if chosen == STATUS_RELEASED else "", search=query, page=page,
    )
    return {
        "rows": rows, "kind": chosen, "q": query, "filters": FILTERS, "counts": await ledger.count_by_kind(session, shop_id),
        "pager": build_list_pager(page=page, page_size=ledger.PAGE_SIZE, fetched=len(rows), total=total),
    }


async def _register(session: AsyncSession, staff: dict, form: Mapping[str, object], deposit: DepositForm) -> int:
    """Write the form's deposit down, sell the account it asks for, and commit; returns the record's id."""
    shop_id = shop_of(staff)
    actor = actor_from_staff(staff, shop_id=shop_id)
    reuse = None
    if str(form.get("reuse_reason") or "").strip():
        if not may_override(staff):
            raise ledger.DepositError("برای ثبت واریز تکراری دسترسی ندارید")
        reuse = ledger.DepositReuse(note=parse_reason(form.get("reuse_reason")), by=actor)
    written = ledger.ManualDeposit(
        deposit.evidence(), deposit.values.get("purpose", ""), deposit.values.get("customer_label"),
        deposit.values.get("note"),
    )
    request_key = parse_request_key(form.get("nonce"))
    sale = read_sale(deposit.values)
    if sale is not None:
        sold = await hand_sale.sell(
            session, staff, shop_id, written, sale, actor=actor, request_key=request_key, reuse=reuse
        )
        return sold.record_id
    record = await ledger.register_deposit(
        session, shop_id, written, actor=actor, request_key=request_key, reuse=reuse
    )
    await session.commit()
    return int(record.id)


def register_deposit_pages(
    app: FastAPI,
    *,
    render: Callable[..., HTMLResponse],
    require_perm: Callable[[str], Callable[..., object]],
    get_db: Callable[..., object],
) -> None:
    require_use = require_perm(ledger.PERMISSION)

    async def verdict(session: AsyncSession, staff: dict, deposit: DepositForm) -> dict[str, object]:
        """What the ledger says about the form so far; nothing until there is something to look for."""
        evidence = deposit.evidence()
        is_known = bool(evidence.amount or evidence.tracking_number or evidence.photos)
        shop_id = shop_of(staff)
        rules = await ledger.shop_rules(session, shop_id)
        matches = await find_matches(session, shop_id, evidence, similar=rules.warns_similar, hints=True) if is_known else []
        return {
            "checked": is_known, "matches": matches, "is_used": any(match.is_certain for match in matches),
            "has_proof": bool(evidence.tracking_number or evidence.photos), "can_override": may_override(staff),
        }

    async def form_page(
        request: Request, session: AsyncSession, staff: dict, values: dict[str, str], *, error: str | None = None,
        found: dict[str, object] | None = None, nonce: str = "",
    ) -> HTMLResponse:
        context = {
            "staff": staff, "v": values, "purposes": ledger.PURPOSES, "flash_err": error, "text_max": TEXT_MAX,
            "nonce": nonce or new_request_key(), "can_override": may_override(staff),
            **await sale_context(session, staff, shop_of(staff), values), **(found or {}),
        }
        return render(request, "deposit_new.html", context, status_code=400 if error else 200)

    @app.get(PAGE, response_class=HTMLResponse)
    async def deposit_list(
        request: Request, staff: dict = Depends(require_use), session: AsyncSession = Depends(get_db)
    ) -> HTMLResponse:
        context = await _list_context(request, session, shop_of(staff))
        return render(request, "deposits.html", context | {"staff": staff})

    @app.get(PAGE + "/new", response_class=HTMLResponse)
    async def deposit_new(
        request: Request, staff: dict = Depends(require_use), session: AsyncSession = Depends(get_db)
    ) -> HTMLResponse:
        return await form_page(request, session, staff, {"purpose": "new"})

    @app.post(PAGE + "/read")
    async def deposit_read(text: str = Form(""), staff: dict = Depends(require_use)) -> dict[str, str]:
        """The facts in a pasted receipt, ready for the form's fields."""
        shop_of(staff)
        facts = read_deposit_text(text)
        return {
            "amount": str(facts.amount or ""), "tracking_number": facts.tracking_number or "",
            "card_last4": facts.card_last4 or "", "paid_on": paid_on_text(facts.paid_on),
        }

    @app.post(PAGE + "/check", response_class=HTMLResponse)
    async def deposit_check(
        request: Request, staff: dict = Depends(require_use), session: AsyncSession = Depends(get_db)
    ) -> HTMLResponse:
        """The verdict fragment under the form; writes nothing."""
        form = await request.form()
        deposit = DepositForm(typed_values(form))
        try:
            deposit.photo = await _photo_of(form)
            context = await verdict(session, staff, deposit)
        except ValueError as exc:
            context = {"check_error": str(exc)}
        return render(request, "_deposit_verdict.html", context | {"staff": staff})

    @app.post(PAGE)
    async def deposit_register(
        request: Request, staff: dict = Depends(require_use), session: AsyncSession = Depends(get_db)
    ):
        form = await request.form()
        deposit = DepositForm(typed_values(form))
        try:
            deposit.photo = await _photo_of(form)
            record_id = await _register(session, staff, form, deposit)
        except ledger.DepositAlreadyUsed as exc:
            await rollback_quiet(session)
            found = await verdict(session, staff, deposit)
            return await form_page(
                request, session, staff, deposit.values, error=str(exc), found=found, nonce=str(form.get("nonce") or "")
            )
        except hand_sale.SaleNotDelivered as exc:
            # The deposit is written down; its page shows what went wrong and how to go on.
            await rollback_quiet(session)
            return RedirectResponse(f"{PAGE}/{exc.record_id}", status_code=303)
        except ValueError as exc:
            await rollback_quiet(session)
            return await form_page(request, session, staff, deposit.values, error=str(exc))
        return RedirectResponse(f"{PAGE}/{record_id}?ok=registered", status_code=303)
