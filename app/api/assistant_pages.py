"""The owner's «دستیار هوشمند» settings: the switch, the connected models, the monthly limit and erasing.

Only the page's own buttons reach a provider: listing a key's models and testing one. A key is read from the
form once, sealed, and never sent back to the browser.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.json_body import json_object
from app.db.session import SessionLocal
from app.services import assistant_models, assistant_settings
from app.services.assistant_model_check import connect_model, retest_model
from app.services.assistant_models import ModelRole
from app.services.assistant_providers import (
    API_KEY_MAX, CUSTOM, MODEL_NAME_MAX, PRESETS, ModelTarget, ProviderError, build_target, list_models,
)
from app.services.assistant_usage import load_usage
from app.services.numbers import to_fa_digits

logger = logging.getLogger(__name__)

PAGE = "/settings/assistant"
NEW_MODEL_PAGE = f"{PAGE}/models/new"
BASE_URL_MAX = 300
MODEL_REQUIRED = "نام مدل را انتخاب کنید یا بنویسید."
TEST_FAILED = "مدل ذخیره شد ولی تست را قبول نشد، پس نقشی ندارد. {}"
# The platform's own assistant account; shops get theirs with their own key.
PLATFORM: int | None = None


def _back(*, ok: str = "", err: str = "") -> RedirectResponse:
    query = f"ok={quote(ok)}" if ok else f"err={quote(err)}"
    return RedirectResponse(f"{PAGE}?{query}", status_code=303)


def token_label(tokens: int) -> str:
    """«۸۴۰ هزار» or «۲ میلیون»: a token count short enough to read at a glance."""
    if tokens >= 1_000_000:
        value = f"{tokens / 1_000_000:.1f}".removesuffix(".0").replace(".", "٫")
        return f"{to_fa_digits(value)} میلیون"
    return f"{to_fa_digits(tokens // 1000)} هزار" if tokens >= 1000 else to_fa_digits(tokens)


def _limit_choices() -> list[tuple[int, str]]:
    return [
        (tokens, "بدون سقف" if tokens == assistant_settings.UNLIMITED else f"{token_label(tokens)} توکن")
        for tokens in assistant_settings.MONTHLY_TOKEN_CHOICES
    ]


def _target_from(body: dict) -> ModelTarget:
    def text(name: str, limit: int) -> str:
        value = body.get(name)
        return value.strip()[: limit + 1] if isinstance(value, str) else ""

    return build_target(
        text("provider", 32), text("model_name", MODEL_NAME_MAX), text("api_key", API_KEY_MAX),
        custom_url=text("base_url", BASE_URL_MAX),
    )


def _problem(exc: Exception) -> JSONResponse:
    return JSONResponse({"error": str(exc)}, status_code=400)


def register_assistant_pages(app: FastAPI, *, render: Callable, require_admin: Callable, get_db: Callable) -> None:
    @app.get(PAGE, response_class=HTMLResponse)
    async def assistant_page(
        request: Request, staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db)
    ) -> HTMLResponse:
        config = await assistant_settings.load_config(session)
        usage = await load_usage(session, shop_id=PLATFORM, limit=config.monthly_tokens)
        return render(request, "settings_assistant.html", {
            "staff": staff,
            "enabled": config.enabled,
            "models": await assistant_models.list_rows(session, shop_id=PLATFORM),
            "usage": usage,
            "used_label": token_label(usage.tokens),
            "limit_label": token_label(usage.limit) if usage.limit else "",
            "limit": config.monthly_tokens,
            "limit_choices": _limit_choices(),
            "flash_ok": request.query_params.get("ok"),
            "flash_err": request.query_params.get("err"),
        })

    @app.get(NEW_MODEL_PAGE, response_class=HTMLResponse)
    async def assistant_model_page(request: Request, staff: dict = Depends(require_admin)) -> HTMLResponse:
        return render(request, "settings_assistant_model.html", {"staff": staff, "providers": PRESETS, "custom": CUSTOM})

    @app.post(f"{PAGE}/switch")
    async def assistant_switch(
        enabled: str = Form(""), _staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db)
    ) -> RedirectResponse:
        await assistant_settings.set_enabled(session, enabled == "1")
        return _back(ok="دستیار روشن شد" if enabled == "1" else "دستیار خاموش شد؛ دکمه‌ها برداشته شدند")

    @app.post(f"{PAGE}/limit")
    async def assistant_limit(
        monthly_tokens: int = Form(...), _staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db)
    ) -> RedirectResponse:
        try:
            await assistant_settings.set_monthly_tokens(session, monthly_tokens)
        except ValueError as exc:
            return _back(err=str(exc))
        return _back(ok="سقف ماهانه ذخیره شد")

    @app.post(f"{PAGE}/erase")
    async def assistant_erase(
        _staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db)
    ) -> RedirectResponse:
        await assistant_settings.erase_everything(session, shop_id=PLATFORM)
        return _back(ok="دستیار خاموش شد و مدل‌ها، کلیدها، گفتگوها و آمار مصرف پاک شدند")

    @app.post(f"{PAGE}/models/list")
    async def assistant_model_names(
        request: Request, _staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db)
    ) -> JSONResponse:
        body = await json_object(request)
        await session.commit()  # nothing stays open while the provider answers
        try:
            return JSONResponse({"models": await list_models(_target_from(body))}, headers={"Cache-Control": "no-store"})
        except (ValueError, ProviderError) as exc:
            return _problem(exc)

    @app.post(f"{PAGE}/models")
    async def assistant_model_add(
        request: Request, _staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db)
    ) -> JSONResponse:
        body = await json_object(request)
        await session.commit()
        try:
            target = _target_from(body)
            if not target.model_name:
                raise ValueError(MODEL_REQUIRED)
            row, report = await connect_model(SessionLocal, target, shop_id=PLATFORM)
        except (ValueError, ProviderError) as exc:
            return _problem(exc)
        if report.passed:
            back = _back(ok=f"مدل تست را قبول شد و ذخیره شد، نقش: {row.role_label}")
        else:
            back = _back(err=TEST_FAILED.format(report.summary))
        return JSONResponse({"redirect": back.headers["location"]})

    _register_model_actions(app, require_admin=require_admin, get_db=get_db)


def _register_model_actions(app: FastAPI, *, require_admin: Callable, get_db: Callable) -> None:
    """The buttons of one saved model."""

    @app.post(f"{PAGE}/models/{{model_id}}/test")
    async def assistant_model_retest(
        model_id: int, _staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db)
    ) -> RedirectResponse:
        await session.commit()
        try:
            report = await retest_model(SessionLocal, model_id, shop_id=PLATFORM)
        except (ValueError, ProviderError) as exc:
            return _back(err=str(exc))
        if report.passed:
            return _back(ok=f"مدل تست را قبول شد. {report.summary}")
        return _back(err=f"مدل تست را قبول نشد و نقشش برداشته شد. {report.summary}")

    @app.post(f"{PAGE}/models/{{model_id}}/role")
    async def assistant_model_role(
        model_id: int, role: ModelRole = Form(...), _staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        try:
            await assistant_models.set_role(session, model_id, role, shop_id=PLATFORM)
        except ValueError as exc:
            return _back(err=str(exc))
        return _back(ok="نقش مدل عوض شد")

    @app.post(f"{PAGE}/models/{{model_id}}/delete")
    async def assistant_model_delete(
        model_id: int, _staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db)
    ) -> RedirectResponse:
        try:
            await assistant_models.delete_model(session, model_id, shop_id=PLATFORM)
        except ValueError as exc:
            return _back(err=str(exc))
        return _back(ok="مدل و کلیدش حذف شدند")
