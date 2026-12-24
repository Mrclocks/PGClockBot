"""Settlement HTTP endpoints — fail-closed, tenant-scoped, mock gated.

Public surface:
  - Checkout go-link — panel-hosted redirect so referrer matches PSP callback host
  - Real PSP return (GET/POST) — verifies via provider API
  - Card-auto webhooks — per-tenant path + HMAC secret from that tenant only
  - BezanBeCard callback/return — tenant path + checkout token; always re-fetches API
  - CardPay webhook/return — tenant path + checkout token (+ signature); always re-fetches API
  - Mock checkout/pay — ONLY when ALLOW_SETTLEMENT_MOCK=1 + one-time token
"""

from __future__ import annotations

import logging
import secrets
import uuid
from html import escape
from typing import Any, Callable

from fastapi import BackgroundTasks, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.error_pages import PAYMENT_TRACKING, render_customer_error
from app.api.login_guard import client_ip
from app.api.variza_webhook_route import register_variza_webhook
from app.db.models import SettlementStatus
from app.services.bot_links import (
    bot_deep_link,
    bot_tg_resolve_link,
    shop_bot_chat_url,
    shop_bot_https_url,
)
from app.services.db_safe import rollback_quiet
from app.services.payment_providers.abangateway import webhook_signature_valid
from app.services.payment_providers.nowpayments import ipn_signature_valid
from app.services.psp_gateways import find_psp_gateway
from app.services.return_limits import MAX_RETURN_BODY, return_allowed
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)

_BOT_RETURN_LABEL = "بازگشت به ربات"
_OPEN_SETTLEMENT_STATUSES = frozenset(
    {
        SettlementStatus.CREATED.value,
        SettlementStatus.AWAITING.value,
        SettlementStatus.SETTLING.value,
    }
)

# Browser tab titles matching the original simple payment-return pages.
_BROWSER_TITLE = {
    "ok": "موفق",
    "pending": "در انتظار",
    "warn": "توجه",
    "error": "ناموفق",
}


async def _bot_return_href(
    session: AsyncSession | None,
    shop_owner_id: int | None,
) -> str:
    """``tg://resolve?domain=…`` (or https t.me fallback) for the return CTA.

    A payment page is shown after the money is settled, so a broken session (a
    best-effort notice that failed earlier in the request) must not turn it into an
    error page: fall back to the platform bot instead.
    """
    if session is not None:
        try:
            return (await shop_bot_chat_url(session, shop_owner_id=shop_owner_id)) or ""
        except SQLAlchemyError:
            logger.warning("shop bot link lookup failed shop=%s", shop_owner_id, exc_info=True)
            await rollback_quiet(session)
    from app.config import get_settings

    uname = get_settings().bot_username
    return bot_tg_resolve_link(uname) or bot_deep_link(uname, "") or ""


def _simple_payment_page(
    *,
    browser_title: str,
    heading: str,
    message: str,
    ok: bool = True,
    status_code: int = 200,
    body_html: str = "",
    bot_href: str = "",
) -> HTMLResponse:
    """Compact card UI that used to complete the Paystar return happily."""
    tone = "ok" if ok else "err"
    mark = "M6 12.5l4 4L18.5 8" if ok else "M12 7v6M12 16.5h.01"
    bot_block = ""
    if bot_href:
        bot_block = (
            f'<p><a class="btn" href="{escape(bot_href, quote=True)}">'
            '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6l6 6-6 6"/></svg>'
            f"{escape(_BOT_RETURN_LABEL)}</a></p>"
        )
    extra = body_html or ""
    # Self-contained on purpose: the bank returns here, and the page must show even when a static file does not load.
    doc = f"""<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"/>
<meta name="color-scheme" content="light dark"/>
<title>{escape(browser_title)}</title>
<style>
@font-face{{font-family:Vazirmatn;src:url(/static/fonts/Vazirmatn-Variable.woff2) format("woff2");font-weight:100 900;font-display:swap}}
:root{{color-scheme:light dark;--bg:#f2f2f7;--card:#fff;--ink:#000;--sub:#6c6c70;--brand:#0071e3;--ok:#1a7f37;--err:#d70015}}
@media (prefers-color-scheme:dark){{:root{{--bg:#000;--card:#1c1c1e;--ink:#fff;--sub:#aeaeb2;--brand:#0071e3;--ok:#4ade80;--err:#ff6961}}}}
*{{box-sizing:border-box}}
body{{display:grid;place-items:center;min-height:100vh;margin:0;padding:24px 16px;background:var(--bg);color:var(--ink);
font:400 15px/1.8 Vazirmatn,Tahoma,Arial,sans-serif}}
.card{{width:min(420px,100%);padding:24px 20px 20px;border-radius:28px;background:var(--card);text-align:center}}
.mark{{display:grid;place-items:center;width:66px;height:66px;margin:0 auto 12px;border-radius:50%;color:var(--{tone});
background:color-mix(in srgb,currentColor 14%,transparent)}}
svg{{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}}
.mark svg{{width:30px;height:30px}}
h1{{margin:0;font-size:22px;line-height:1.5}}
p{{margin:8px 0 0}}
.btn{{display:flex;align-items:center;justify-content:center;gap:8px;width:100%;min-height:46px;margin-top:20px;padding:0 20px;border:0;
border-radius:999px;background:var(--brand);color:#fff;font:600 15px/1 Vazirmatn,Tahoma,Arial,sans-serif;text-decoration:none;cursor:pointer}}
.muted{{color:var(--sub);font-size:13px}}
</style>
</head>
<body><div class="card">
<div class="mark" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="{mark}"/></svg></div>
<h1>{escape(heading)}</h1>
<p>{escape(message)}</p>
{extra}
{bot_block}
</div></body>
</html>"""
    return HTMLResponse(doc, status_code=status_code)


async def _status(
    request: Request,
    session: AsyncSession | None = None,
    *,
    shop_owner_id: int | None = None,
    kind: str,
    title: str,
    message: str,
    http_status: int = 200,
    watermark: str | None = None,
    body_html: str = "",
):
    del request, watermark  # kept for call-site compatibility
    bot_href = await _bot_return_href(session, shop_owner_id)
    ok = kind in {"ok", "200"}
    browser_title = _BROWSER_TITLE.get(kind, title)
    return _simple_payment_page(
        browser_title=browser_title,
        heading=title,
        message=message,
        ok=ok,
        status_code=http_status,
        body_html=body_html,
        bot_href=bot_href,
    )


def _sig_from_headers(request: Request) -> str:
    signature = (
        request.headers.get("x-signature")
        or request.headers.get("x-card-auto-signature")
        or request.headers.get("x-hub-signature-256")
        or ""
    )
    if signature.lower().startswith("sha256="):
        signature = signature.split("=", 1)[1]
    return signature.strip()


async def _request_callback_params(request: Request) -> dict[str, str]:
    """Merge query string and POST form/json body (Paystar often POSTs the return)."""
    params: dict[str, str] = {
        str(k): str(v) for k, v in request.query_params.multi_items()
    }
    if request.method.upper() != "POST":
        return params
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        try:
            body = await request.json()
        except Exception:
            body = None
        if isinstance(body, dict):
            for key, value in body.items():
                if value is not None:
                    params[str(key)] = str(value)
        return params
    try:
        form = await request.form()
    except Exception:
        return params
    for key, value in form.multi_items():
        params[str(key)] = str(value)
    return params


async def _payment_tracking_page(
    request: Request,
    session: AsyncSession,
    *,
    shop_owner_id: int | None,
    settlement_id: int,
) -> Response:
    """Page for a payment return that failed unexpectedly after the gateway was paid.

    Settling commits its own state before anything that can fail (the claim is
    reverted to awaiting, or the approved payment is queued for delivery), and the
    settlement poller re-verifies open payments. So the payer is told the payment is
    being followed up, with a reference that matches the server log.
    """
    ref = uuid.uuid4().hex[:8]
    logger.exception(
        "payment return failed ref=%s settlement=%s path=%s",
        ref,
        settlement_id,
        request.url.path,
    )
    await rollback_quiet(session)
    return render_customer_error(
        request,
        status_code=202,
        ref=ref,
        text=PAYMENT_TRACKING,
        bot_href=await shop_bot_chat_url(session, shop_owner_id=shop_owner_id) or "",
        bot_https_href=await shop_bot_https_url(session, shop_owner_id=shop_owner_id) or "",
    )


def _register_checkout_go(app: Any, get_db: Callable[..., Any]) -> None:
    @app.get("/payments/settlement/go/{settlement_id}")
    async def settlement_checkout_go(
        settlement_id: int,
        request: Request,
        session: AsyncSession = Depends(get_db),
    ):
        """302 to checkout after token check — keeps referrer on the panel host."""
        from app.db.models import PaymentSettlement

        token = (request.query_params.get("t") or "").strip()
        settlement = await session.get(PaymentSettlement, settlement_id)
        expected = (settlement.checkout_token if settlement else "") or ""
        if (
            not settlement
            or not token
            or not expected
            or not secrets.compare_digest(token, expected)
        ):
            return await _status(
                request,
                session,
                kind="error",
                title="لینک نامعتبر است",
                message="به ربات برگردید و دوباره پرداخت را شروع کنید.",
                http_status=404,
                watermark="404",
            )
        if settlement.status == SettlementStatus.SETTLED.value:
            return await _status(
                request,
                session,
                shop_owner_id=settlement.shop_owner_id,
                kind="ok",
                title="قبلاً تأیید شده",
                message="می‌توانید به تلگرام برگردید.",
                watermark="OK",
            )
        target = (settlement.checkout_url or "").strip()
        if not target.startswith("https://"):
            return await _status(
                request,
                session,
                shop_owner_id=settlement.shop_owner_id,
                kind="error",
                title="لینک پرداخت آماده نیست",
                message="به ربات برگردید و دوباره تلاش کنید.",
                http_status=400,
                watermark="ERR",
            )
        return RedirectResponse(url=target, status_code=302)


def _card_match_return_page(settlement: Any) -> tuple[str, str, str]:
    """What the payer sees after the payment page; never internal ids or reasons."""
    status = settlement.status
    error = str(settlement.error_message or "")
    if status == SettlementStatus.SETTLED.value:
        return "ok", "پرداخت تأیید شد", "سرویس در تلگرام برای شما فرستاده شد."
    if error.startswith("review:") or status == SettlementStatus.FAILED.value:
        return (
            "warn",
            "پرداخت در حال بررسی است",
            "فروشگاه واریز را بررسی می‌کند و نتیجه در ربات به شما اطلاع داده می‌شود.",
        )
    if status == SettlementStatus.EXPIRED.value:
        return (
            "error",
            "مهلت پرداخت تمام شد",
            "به ربات برگردید و دوباره پرداخت را شروع کنید.",
        )
    return (
        "pending",
        "هنوز واریزی ثبت نشده",
        "بعد از واریز دقیقِ مبلغ یکتا، تأیید و تحویل خودکار انجام می‌شود.",
    )


def _register_mock_psp(app: Any, get_db: Callable[..., Any]) -> None:
    @app.get("/payments/settlement/mock/checkout", response_class=HTMLResponse)
    async def mock_checkout_page(
        request: Request,
        session: AsyncSession = Depends(get_db),
    ):
        from app.db.models import PaymentSettlement
        from app.services.payment_settlement import CHANNEL_PSP, settlement_mock_allowed

        if not settlement_mock_allowed():
            return Response(status_code=404, content="Not Found")

        sid = request.query_params.get("settlement_id") or ""
        token = (request.query_params.get("token") or "").strip()
        try:
            settlement_id = int(sid)
        except (TypeError, ValueError):
            return await _status(
                request,
                session,
                kind="error",
                title="درخواست نامعتبر",
                message="شناسه تسویه درست نیست.",
                http_status=400,
            )
        settlement = await session.get(PaymentSettlement, settlement_id)
        if (
            not settlement
            or settlement.channel != CHANNEL_PSP
            or settlement.provider != "mock"
        ):
            return await _status(
                request,
                session,
                kind="error",
                title="درخواست نامعتبر",
                message="این صفحه درگاه آزمایشی یافت نشد.",
                http_status=404,
                watermark="404",
            )
        from app.services.payment_settlement import _require_mock_token

        shop_id = settlement.shop_owner_id
        try:
            _require_mock_token(settlement, token)
        except ValueError:
            return await _status(
                request,
                session,
                shop_owner_id=shop_id,
                kind="error",
                title="درخواست نامعتبر",
                message="توکن این درگاه آزمایشی درست نیست.",
                http_status=403,
                watermark="403",
            )

        if settlement.status == SettlementStatus.SETTLED.value:
            return await _status(
                request,
                session,
                shop_owner_id=shop_id,
                kind="ok",
                title="قبلاً تسویه شده",
                message="این پرداخت پیش‌تر تأیید شده است.",
                watermark="OK",
            )

        amount = int(settlement.amount)
        body = f"""
<p>مبلغ: <b dir="ltr">{amount:,}</b> تومان</p>
<form method="post" action="/payments/settlement/mock/pay">
  <input type="hidden" name="settlement_id" value="{int(settlement.id)}"/>
  <input type="hidden" name="amount" value="{amount}"/>
  <input type="hidden" name="token" value="{escape(token)}"/>
  <button class="btn" type="submit">پرداخت آزمایشی موفق</button>
</form>
<p class="muted">فقط با ALLOW_SETTLEMENT_MOCK=1</p>
"""
        return await _status(
            request,
            session,
            shop_owner_id=shop_id,
            kind="pending",
            title="درگاه آزمایشی (Mock)",
            message="برای ادامه دکمهٔ زیر را بزنید.",
            watermark="MOCK",
            body_html=body,
        )

    @app.post("/payments/settlement/mock/pay", response_class=HTMLResponse)
    async def mock_pay(
        request: Request,
        settlement_id: int = Form(...),
        amount: int = Form(...),
        token: str = Form(...),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.payment_settlement import (
            deliver_psp_once,
            mock_psp_pay,
            settlement_mock_allowed,
        )

        if not settlement_mock_allowed():
            return Response(status_code=404, content="Not Found")
        try:
            settlement = await mock_psp_pay(
                session,
                settlement_id=settlement_id,
                amount=amount,
                token=token,
            )
        except ValueError:
            return await _status(
                request,
                session,
                kind="error",
                title="تسویه ناموفق",
                message="درخواست رد شد.",
                http_status=400,
            )
        if settlement.status == SettlementStatus.SETTLED.value:
            try:
                await deliver_psp_once(session, settlement)
            except Exception:
                logger.exception("mock pay notify failed settlement=%s", settlement.id)
        return await _status(
            request,
            session,
            shop_owner_id=settlement.shop_owner_id,
            kind="ok",
            title="پرداخت آزمایشی تأیید شد",
            message="می‌توانید به تلگرام برگردید.",
            watermark="OK",
        )


async def _psp_return_unverified_page(
    request: Request,
    session: AsyncSession,
    settlement_id: int,
    params: dict[str, str],
) -> HTMLResponse:
    """The payment was not confirmed on this visit: say why without alarming the payer.

    A settlement that is still open is not a failure: the customer cancelled at the
    bank, or the gateway has not reported the payment yet and the bot keeps checking.
    """
    from app.db.models import PaymentSettlement
    from app.services.db_safe import rollback_quiet
    from app.services.payment_settlement import callback_indicates_user_abort

    # Reload after the failed verify so the page reflects what was committed.
    await rollback_quiet(session)
    settlement = await session.get(PaymentSettlement, settlement_id)
    shop_owner_id = settlement.shop_owner_id if settlement else None
    if settlement is None or settlement.status not in _OPEN_SETTLEMENT_STATUSES:
        return await _status(
            request,
            session,
            shop_owner_id=shop_owner_id,
            kind="error",
            title="تأیید پرداخت ناموفق",
            message="اگر مبلغ کم شده با پشتیبانی تماس بگیرید.",
            http_status=400,
        )
    if callback_indicates_user_abort(params):
        return await _status(
            request,
            session,
            shop_owner_id=shop_owner_id,
            kind="warn",
            title="پرداخت انجام نشد",
            message=(
                "پرداخت در درگاه تکمیل نشد. اگر مبلغی کسر شده باشد، بانک طبق روال خود آن را برمی‌گرداند. "
                "به ربات برگردید و در صورت تمایل دوباره پرداخت کنید."
            ),
        )
    return await _status(
        request,
        session,
        shop_owner_id=shop_owner_id,
        kind="pending",
        title="پرداخت هنوز تأیید نشده",
        message="اگر پرداخت را کامل کرده‌اید به ربات برگردید؛ تأیید و تحویل خودکار انجام می‌شود.",
    )


async def _abangateway_signature_rejected(
    provider: str, request: Request, session: AsyncSession, settlement: Any, body: bytes
) -> Response | None:
    """AbanGateway posts its webhook to the return address: once the shop saved a signing
    key, an unsigned or wrongly signed POST is refused before anything else runs.

    Without a key the POST is still harmless: it only triggers the read-only inquiry.
    """
    if provider != "abangateway" or request.method.upper() != "POST":
        return None
    ui = await get_all_settings(session, reseller_id=settlement.shop_owner_id)
    gateway = find_psp_gateway(ui, settlement.gateway_id)
    secret = (gateway.webhook_secret if gateway else "").strip()
    signature = request.headers.get("x-signature") or ""
    if not secret or webhook_signature_valid(secret=secret, body=body, signature=signature):
        return None
    logger.info("abangateway webhook signature rejected settlement=%s", settlement.id)
    return JSONResponse({"received": False}, status_code=401)


async def _nowpayments_signature_rejected(
    provider: str, request: Request, session: AsyncSession, settlement: Any, body: bytes
) -> Response | None:
    """NOWPayments posts its IPN to the return address: once the shop saved an IPN secret,
    an unsigned or wrongly signed POST is refused before anything else runs.

    Without a secret the POST is still harmless: verify looks the payment up with the API key.
    """
    if provider != "nowpayments" or request.method.upper() != "POST":
        return None
    ui = await get_all_settings(session, reseller_id=settlement.shop_owner_id)
    gateway = find_psp_gateway(ui, settlement.gateway_id)
    secret = (gateway.webhook_secret if gateway else "").strip()
    signature = request.headers.get("x-nowpayments-sig") or ""
    if not secret or ipn_signature_valid(secret=secret, body=body, signature=signature):
        return None
    logger.info("nowpayments ipn signature rejected settlement=%s", settlement.id)
    return JSONResponse({"ok": False}, status_code=401)


async def _refuse_flood(request: Request, session: AsyncSession, settlement_id: int) -> Response | None:
    """Answer a too frequent or too large return here; None when it may go on, its body then being cached."""
    if not return_allowed(client_ip(request), settlement_id):
        return await _status(
            request, session, kind="pending", title="کمی صبر کنید",
            message="درخواست‌ها پشت سر هم بود. یک دقیقه بعد صفحه را تازه کنید؛ پرداخت شما گم نمی‌شود.",
            http_status=429,
        )
    body = await _bounded_body(request, MAX_RETURN_BODY)
    if body is None:
        return Response(status_code=413, content="Too Large")
    request._body = body  # what Request.body() caches: the readers after this parse the same copy
    return None


def _register_psp_return(app: Any, get_db: Callable[..., Any]) -> None:
    @app.api_route(
        "/payments/settlement/psp/{provider}/return/{settlement_id}",
        methods=["GET", "POST"],
    )
    async def psp_return(
        provider: str,
        settlement_id: int,
        request: Request,
        session: AsyncSession = Depends(get_db),
    ):
        from app.db.models import PaymentSettlement
        from app.services.payment_settlement import (
            complete_psp_return,
            deliver_psp_once,
            settlement_mock_allowed,
        )
        from app.services.psp_settlement_review import is_in_review

        provider_l = (provider or "").strip().lower()
        if provider_l == "mock" and not settlement_mock_allowed():
            return Response(status_code=404, content="Not Found")

        # Read the raw body before any form parsing: Request.form() consumes
        # the stream, so a later Request.body() would raise "Stream consumed".
        refused = await _refuse_flood(request, session, settlement_id)
        if refused is not None:
            return refused
        body = await request.body()
        params = await _request_callback_params(request)
        pre = await session.get(PaymentSettlement, settlement_id)
        if not pre:
            return await _status(
                request,
                session,
                kind="error",
                title="تسویه یافت نشد",
                message="اگر مبلغ کم شده با پشتیبانی تماس بگیرید.",
                http_status=404,
                watermark="404",
            )
        reseller_id = pre.shop_owner_id
        rejected = await _abangateway_signature_rejected(
            provider_l, request, session, pre, body
        ) or await _nowpayments_signature_rejected(provider_l, request, session, pre, body)
        if rejected is not None:
            return rejected

        # TonPays webhook: POST with a JSON body + X-TonPays-Signature.
        # The secret belongs to the gateway that created this settlement; never
        # fall back to a platform-wide secret (shop tenancy, AGENTS section 3).
        if provider_l == "tonpays" and request.method.upper() == "POST":
            from app.services.payment_providers import verify_tonpays_webhook
            from app.services.psp_gateways import find_psp_gateway
            from app.services.users import get_all_settings as _tp_get_all_settings

            signature = (request.headers.get("x-tonpays-signature") or "").strip()
            # body already read at line 502 before _request_callback_params consumed the stream
            ui = await _tp_get_all_settings(session, reseller_id=reseller_id)
            gateway = find_psp_gateway(ui, getattr(pre, "gateway_id", None))
            tp_secret = str((gateway.webhook_secret if gateway else "") or "").strip()
            # No secret configured -> verification is skipped (secret is optional).
            if tp_secret:
                wh = await verify_tonpays_webhook(
                    api_key=str(gateway.merchant_id or "") if gateway else "",
                    webhook_secret=tp_secret,
                    body=body,
                    signature=signature,
                )
                if wh is not None and not wh.ok:
                    from fastapi.responses import HTMLResponse
                    return HTMLResponse(
                        "<!DOCTYPE html><html lang=\"fa\" dir=\"rtl\">"
                        "<body>امضای وب‌هوک نامعتبر است.</body></html>",
                        status_code=400,
                    )

        try:
            settlement = await complete_psp_return(
                session,
                provider=provider_l,
                settlement_id=settlement_id,
                callback_params=params,
                reseller_id=reseller_id,
            )
            logger.info(
                "psp return processed settlement=%s provider=%s status=%s",
                settlement_id, provider_l, settlement.status,
                extra={"settlement_id": settlement_id, "provider": provider_l, "status": settlement.status, "shop_id": reseller_id},
            )
        except ValueError:
            return await _psp_return_unverified_page(request, session, settlement_id, params)
        except Exception:
            logger.exception(
                "psp return failed settlement=%s provider=%s",
                settlement_id, provider_l,
                extra={"settlement_id": settlement_id, "provider": provider_l, "shop_id": reseller_id},
            )
            return await _payment_tracking_page(
                request, session, shop_owner_id=reseller_id, settlement_id=settlement_id
            )
        if settlement.status == SettlementStatus.SETTLED.value:
            # Read before the notice: a failed notice may roll back and expire the row.
            settled_id = int(settlement.id)
            settled_shop_id = settlement.shop_owner_id
            try:
                await deliver_psp_once(session, settlement)
            except Exception:
                logger.exception(
                    "psp return notify failed settlement=%s",
                    settled_id,
                    extra={"settlement_id": settled_id, "event": "notify_failed"},
                )
            return await _status(
                request,
                session,
                shop_owner_id=settled_shop_id,
                kind="ok",
                title="پرداخت تأیید شد",
                message="می‌توانید به تلگرام برگردید.",
                watermark="OK",
            )
        if settlement.status == SettlementStatus.AWAITING.value:
            return await _status(
                request,
                session,
                shop_owner_id=settlement.shop_owner_id,
                kind="pending",
                title="پرداخت هنوز تأیید نشده",
                message="اگر پرداخت را کامل کردید کمی صبر کنید یا به ربات برگردید.",
                watermark="…",
            )
        if is_in_review(settlement):
            return await _status(
                request,
                session,
                shop_owner_id=settlement.shop_owner_id,
                kind="warn",
                title="پرداخت در حال بررسی است",
                message="پرداخت شما ثبت شد و فروشگاه آن را بررسی می‌کند؛ نتیجه در ربات اطلاع داده می‌شود.",
                watermark="!",
            )
        return await _status(
            request,
            session,
            shop_owner_id=settlement.shop_owner_id,
            kind="warn",
            title="پرداخت تکمیل نشد",
            message="می‌توانید به ربات برگردید و دوباره تلاش کنید.",
            watermark="!",
        )


def _register_blupal(app: Any, get_db: Callable[..., Any]) -> None:
    @app.post("/payments/settlement/blupal/{tenant_key}/webhook/{token}")
    async def blupal_webhook(
        tenant_key: int, token: str, request: Request, session: AsyncSession = Depends(get_db)
    ) -> JSONResponse:
        from app.services.blupal_webhook import schedule_inquiry, valid_token

        if not valid_token(tenant_key, token):
            return JSONResponse({"received": False}, status_code=404)

        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 65536:
                return JSONResponse({"received": False}, status_code=413)
            body.extend(chunk)
        accepted = await schedule_inquiry(session, tenant_key, bytes(body))
        return JSONResponse({"received": accepted}, status_code=200 if accepted else 400)


def _register_card_auto(app: Any, get_db: Callable[..., Any]) -> None:
    async def _card_auto_webhook_for_shop(
        request: Request,
        session: AsyncSession,
        *,
        shop_owner_id: int | None,
    ):
        from app.services.payment_settlement import deliver_psp_once, handle_card_auto_webhook

        body = await request.body()
        if len(body) > 64 * 1024:
            return JSONResponse({"ok": False}, status_code=413)
        try:
            settlement = await handle_card_auto_webhook(
                session,
                body=body,
                signature=_sig_from_headers(request),
                shop_owner_id=shop_owner_id,
            )
        except ValueError as exc:
            logger.info("card-auto webhook rejected shop=%s: %s", shop_owner_id, exc)
            return JSONResponse({"ok": False}, status_code=400)
        if settlement.status == SettlementStatus.SETTLED.value:
            # Claims the notice first, so a repeated webhook does not notify again.
            await deliver_psp_once(session, settlement)
        return JSONResponse(
            {
                "ok": True,
                "settlement_id": int(settlement.id),
                "status": settlement.status,
            }
        )

    @app.post("/payments/settlement/card-auto/platform/webhook")
    async def card_auto_webhook_platform(
        request: Request,
        session: AsyncSession = Depends(get_db),
    ):
        return await _card_auto_webhook_for_shop(request, session, shop_owner_id=None)

    @app.post("/payments/settlement/card-auto/shop/{reseller_id}/webhook")
    async def card_auto_webhook_shop(
        reseller_id: int,
        request: Request,
        session: AsyncSession = Depends(get_db),
    ):
        from app.db.models import BotUser, Role

        if reseller_id <= 0:
            return JSONResponse({"ok": False}, status_code=404)
        owner = await session.get(BotUser, int(reseller_id))
        if not owner or owner.role != Role.RESELLER.value:
            return JSONResponse({"ok": False}, status_code=404)
        return await _card_auto_webhook_for_shop(
            request, session, shop_owner_id=int(reseller_id)
        )

    @app.api_route(
        "/payments/settlement/card-auto/webhook",
        methods=["GET", "POST"],
    )
    async def card_auto_webhook_legacy_removed():
        return JSONResponse(
            {
                "ok": False,
                "error": "use /card-auto/platform/webhook or /card-auto/shop/{id}/webhook",
            },
            status_code=410,
        )


def _register_bbc(app: Any, get_db: Callable[..., Any]) -> None:
    async def _bbc_finish(
        request: Request,
        session: AsyncSession,
        *,
        tenant_key: int,
        settlement_id: int,
        token: str,
        as_html: bool,
    ):
        from app.services.bbc_settlement import handle_bbc_link

        try:
            settlement = await handle_bbc_link(
                session, settlement_id=settlement_id, tenant_key=tenant_key, token=token
            )
        except ValueError:
            logger.info("bbc link rejected tenant=%s settlement=%s", tenant_key, settlement_id)
            if as_html:
                shop_id = int(tenant_key) if int(tenant_key) > 0 else None
                return await _status(
                    request,
                    session,
                    shop_owner_id=shop_id,
                    kind="error",
                    title="این لینک پرداخت معتبر نیست",
                    message="به ربات برگردید و وضعیت سفارش را آنجا ببینید.",
                    http_status=404,
                    watermark="404",
                )
            return JSONResponse({"ok": False}, status_code=404)
        except Exception:
            if as_html:
                return await _payment_tracking_page(
                    request,
                    session,
                    shop_owner_id=int(tenant_key) if int(tenant_key) > 0 else None,
                    settlement_id=settlement_id,
                )
            # Server-to-server callback: the payer never sees it, and the BBC poller settles anyway.
            logger.exception("bbc callback failed settlement=%s", settlement_id)
            await rollback_quiet(session)
            return JSONResponse({"ok": False}, status_code=500)
        if not as_html:
            return JSONResponse({"ok": True})
        kind, title, message = _card_match_return_page(settlement)
        return await _status(
            request,
            session,
            shop_owner_id=settlement.shop_owner_id,
            kind=kind,
            title=title,
            message=message,
            watermark="OK" if kind == "ok" else kind.upper()[:4],
        )

    @app.api_route(
        "/payments/settlement/bbc/tenant/{tenant_key}/callback/{settlement_id}",
        methods=["GET", "POST"],
    )
    async def bbc_callback(
        tenant_key: int,
        settlement_id: int,
        request: Request,
        session: AsyncSession = Depends(get_db),
    ):
        token = (request.query_params.get("t") or "").strip()
        return await _bbc_finish(
            request,
            session,
            tenant_key=tenant_key,
            settlement_id=settlement_id,
            token=token,
            as_html=False,
        )

    @app.get("/payments/settlement/bbc/tenant/{tenant_key}/return/{settlement_id}")
    async def bbc_return(
        tenant_key: int,
        settlement_id: int,
        request: Request,
        session: AsyncSession = Depends(get_db),
    ):
        token = (request.query_params.get("t") or "").strip()
        return await _bbc_finish(
            request,
            session,
            tenant_key=tenant_key,
            settlement_id=settlement_id,
            token=token,
            as_html=True,
        )


async def _bounded_body(request: Request, limit: int) -> bytes | None:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            return None
        body.extend(chunk)
    return bytes(body)


def _register_cardpay(app: Any, get_db: Callable[..., Any]) -> None:
    @app.post("/payments/settlement/cardpay/tenant/{tenant_key}/callback/{settlement_id}")
    async def cardpay_webhook(
        tenant_key: int,
        settlement_id: int,
        request: Request,
        background: BackgroundTasks,
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.cardpay_settlement import MAX_WEBHOOK_BODY, accept_cardpay_webhook, check_after_webhook
        from app.services.payment_providers.cardpay import SIGNATURE_HEADER

        body = await _bounded_body(request, MAX_WEBHOOK_BODY)
        if body is None:
            return JSONResponse({"received": False}, status_code=413)
        try:
            due = await accept_cardpay_webhook(
                session,
                settlement_id=settlement_id,
                tenant_key=tenant_key,
                token=(request.query_params.get("t") or "").strip(),
                body=body,
                signature=request.headers.get(SIGNATURE_HEADER),
            )
        except ValueError:
            logger.info("cardpay webhook rejected tenant=%s settlement=%s", tenant_key, settlement_id)
            return JSONResponse({"received": False}, status_code=404)
        except PermissionError:
            logger.warning("cardpay webhook signature invalid tenant=%s settlement=%s", tenant_key, settlement_id)
            return JSONResponse({"received": False}, status_code=401)
        if due:
            # CardPay sends webhooks while serving another request; it is asked only after this answer.
            background.add_task(check_after_webhook, settlement_id)
        return JSONResponse({"received": True})

    @app.get("/payments/settlement/cardpay/tenant/{tenant_key}/return/{settlement_id}")
    async def cardpay_return(
        tenant_key: int,
        settlement_id: int,
        request: Request,
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.cardpay_settlement import handle_cardpay_return

        shop_id = int(tenant_key) if int(tenant_key) > 0 else None
        try:
            settlement = await handle_cardpay_return(
                session,
                settlement_id=settlement_id,
                tenant_key=tenant_key,
                token=(request.query_params.get("t") or "").strip(),
            )
        except ValueError:
            logger.info("cardpay link rejected tenant=%s settlement=%s", tenant_key, settlement_id)
            return await _status(
                request,
                session,
                shop_owner_id=shop_id,
                kind="error",
                title="این لینک پرداخت معتبر نیست",
                message="به ربات برگردید و وضعیت سفارش را آنجا ببینید.",
                http_status=404,
            )
        except Exception:
            return await _payment_tracking_page(request, session, shop_owner_id=shop_id, settlement_id=settlement_id)
        kind, title, message = _card_match_return_page(settlement)
        return await _status(
            request, session, shop_owner_id=settlement.shop_owner_id, kind=kind, title=title, message=message
        )


def register_settlement_pages(app, *, get_db):
    _register_checkout_go(app, get_db)
    _register_mock_psp(app, get_db)
    _register_psp_return(app, get_db)
    _register_blupal(app, get_db)
    register_variza_webhook(app, get_db)
    _register_card_auto(app, get_db)
    _register_bbc(app, get_db)
    _register_cardpay(app, get_db)
