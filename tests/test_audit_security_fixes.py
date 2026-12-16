"""Regression tests for security, tenancy, payment, and infrastructure fixes."""

from __future__ import annotations

import asyncio
import json
import zipfile
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from app.services import setup_wizard, ssl_certs
from app.services.action_center import check_pg_connection
from app.services.backup_restore import WEB_SECRET_MEMBER
from app.services.backup_telegram import _strip_web_secret_copy
from app.services.payment_providers.base import CheckoutRequest
from app.services.payment_providers.card_auto import parse_card_auto_event
from app.services.payment_providers.nowpayments import _payment_result
from app.services.payment_providers.zarinpal import ZarinpalAdapter


def test_update_env_keys_blocks_newline_injection_and_preserves_backslashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        'PG_PASSWORD="old"\nWEB_SECRET="0123456789abcdef0123456789abcdef"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(setup_wizard, "ENV_PATH", env_file)

    setup_wizard.update_env_keys({"PG_PASSWORD": "pass\\1\nADMIN_IDS=999999"})

    lines = [ln for ln in env_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert not any(ln.startswith("ADMIN_IDS=") for ln in lines)
    assert len(lines) == 2
    assert (env_file.stat().st_mode & 0o777) == 0o600


def test_parse_card_auto_event_rejects_boolean_amount() -> None:
    with pytest.raises(ValueError, match="amount invalid"):
        parse_card_auto_event({"amount": True, "external_ref": "ref-1", "payment_id": 1})


def test_nowpayments_payment_result_rejects_underpaid_price_amount() -> None:
    data = {
        "order_id": "ord-1",
        "price_currency": "usd",
        "price_amount": "1.00",
        "payment_status": "finished",
        "updated_at": "2026-12-16T00:00:00Z",
    }
    res = _payment_result(
        data,
        invoice_id="inv-1",
        payment_id="pay-1",
        amount=500_000,
        order_id="ord-1",
        expected_price_usd=Decimal("10.00"),
    )
    assert res.ok is False
    assert res.review_reason == "amount_mismatch"

    ok_res = _payment_result(
        {**data, "price_amount": "10.00"},
        invoice_id="inv-1",
        payment_id="pay-1",
        amount=500_000,
        order_id="ord-1",
        expected_price_usd=Decimal("10.00"),
    )
    assert ok_res.ok is True


def test_zarinpal_rejects_invalid_currency_and_amount() -> None:
    async def _run() -> None:
        adapter = ZarinpalAdapter(merchant_id="12345678-1234-1234-1234-123456789012", sandbox=True)
        with pytest.raises(ValueError, match="ارز"):
            await adapter.create_checkout(
                CheckoutRequest(
                    settlement_id=1,
                    payment_id=1,
                    amount=10_000,
                    currency="USD",
                    description="test",
                    callback_url="https://example.com/cb",
                    return_url="https://example.com/cb",
                    metadata={},
                )
            )
        with pytest.raises(ValueError, match="مبلغ"):
            await adapter.create_checkout(
                CheckoutRequest(
                    settlement_id=1,
                    payment_id=1,
                    amount=0,
                    currency="IRT",
                    description="test",
                    callback_url="https://example.com/cb",
                    return_url="https://example.com/cb",
                    metadata={},
                )
            )

    asyncio.run(_run())


def test_check_pg_connection_refuses_owner_fallback_when_disabled() -> None:
    async def _run() -> None:
        with patch("app.services.pasarguard.get_pg") as mock_get_pg:
            res = await check_pg_connection(reseller_user_id=None, session=None, allow_owner_fallback=False)
        assert res["ok"] is False
        mock_get_pg.assert_not_called()

    asyncio.run(_run())


def test_telegram_backup_strips_web_secret_when_include_env_false(tmp_path: Path) -> None:
    archive = tmp_path / "backup.zip"
    manifest = {
        "files": [
            {"path": "postgres.dump", "sha256": "aaa", "size": 4},
            {"path": WEB_SECRET_MEMBER, "sha256": "bbb", "size": 6},
        ],
        "file_count": 2,
    }
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("postgres.dump", b"dump")
        zf.writestr(WEB_SECRET_MEMBER, "super-secret")

    stripped = _strip_web_secret_copy(archive)
    assert stripped is not None
    try:
        assert (stripped.stat().st_mode & 0o777) == 0o600
        with zipfile.ZipFile(stripped, "r") as zf:
            assert WEB_SECRET_MEMBER not in zf.namelist()
            assert "postgres.dump" in zf.namelist()
            updated = json.loads(zf.read("manifest.json").decode("utf-8"))
            assert updated["file_count"] == 1
            assert all(f["path"] != WEB_SECRET_MEMBER for f in updated["files"])
    finally:
        stripped.unlink(missing_ok=True)


def test_ssl_certs_rejects_flag_like_email(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ssl_certs, "read_meta", lambda: {})
    monkeypatch.setattr(ssl_certs, "_set_progress", lambda **kwargs: None)
    monkeypatch.setattr(ssl_certs, "_clear_pending_issue", lambda *args, **kwargs: None)

    res = ssl_certs.issue_or_renew(domain="panel.example.com", email="--config-dir@evil.com")
    assert res["ok"] is False
    assert "ایمیل" in str(res.get("error") or "")


def test_admin_settings_handlers_are_wrapped_by_settings_actor_required() -> None:
    from app.bot.handlers import admin_settings

    wrapped_names = [
        h.callback.__name__
        for h in admin_settings.router.callback_query.handlers
        if getattr(h.callback, "__wrapped__", None) is not None
    ]
    assert "settings_section" in wrapped_names
    assert "trial_ask_name" in wrapped_names


def test_ensure_trial_ignores_reseller_trial_plans() -> None:
    async def _run() -> None:
        from app.bot.handlers.admin_plans import _ensure_trial as plans_ensure_trial
        from app.bot.handlers.admin_settings import _ensure_trial as settings_ensure_trial
        from app.db.models import BotUser, Plan
        from tests.postgres_support import isolated_database

        async with isolated_database(create_tables=True) as db:
            async with db.Session() as session:
                reseller = BotUser(
                    telegram_id=910001, full_name="Shop", role="reseller", referral_code="REF910001"
                )
                session.add(reseller)
                await session.flush()
                shop_trial = Plan(
                    name="Shop Trial",
                    price=0,
                    duration_days=1,
                    is_trial=True,
                    is_active=True,
                    owner_reseller_id=reseller.id,
                )
                session.add(shop_trial)
                await session.commit()

                platform_trial = await plans_ensure_trial(session)
                assert platform_trial.owner_reseller_id is None
                assert platform_trial.id != shop_trial.id

                same_trial = await settings_ensure_trial(session)
                assert same_trial.id == platform_trial.id

    asyncio.run(_run())


def test_reject_application_is_atomic_against_already_approved() -> None:
    async def _run() -> None:
        from sqlalchemy import update

        from app.db.models import BotUser, ResellerApplication, ResellerApplicationStatus, ResellerPlan
        from app.services.resellers import reject_application
        from tests.postgres_support import isolated_database

        async with isolated_database(create_tables=True) as db:
            async with db.Session() as session:
                user = BotUser(
                    telegram_id=910002, full_name="Applicant", role="user", referral_code="REF910002"
                )
                rplan = ResellerPlan(name="Starter", price=100_000, is_active=True)
                session.add_all([user, rplan])
                await session.flush()
                app_row = ResellerApplication(
                    user_id=user.id,
                    plan_id=rplan.id,
                    requested_username="shop1",
                    status=ResellerApplicationStatus.AWAITING_APPROVAL.value,
                )
                session.add(app_row)
                await session.commit()

                # Concurrent worker approves the application in another transaction.
                async with db.Session() as other:
                    await other.execute(
                        update(ResellerApplication)
                        .where(ResellerApplication.id == app_row.id)
                        .values(status=ResellerApplicationStatus.APPROVED.value)
                    )
                    await other.commit()

                # Stale in-memory app_row still says awaiting_approval, but DB conditional UPDATE rejects it.
                with pytest.raises(ValueError, match="وضعیت درخواست"):
                    await reject_application(session, app_row, reviewer_tg=1)

    asyncio.run(_run())


def test_apply_service_addon_holds_for_review_on_unknown_timeout() -> None:
    async def _run() -> None:
        from app.db.models import BotUser, Order, OrderStatus, ServiceAddonPack, UserService
        from app.services.service_addons import PanelWriteUnknown, apply_service_addon, format_addon_note
        from app.services.service_renewals import RenewalPendingReview
        from tests.postgres_support import isolated_database

        async with isolated_database(create_tables=True) as db:
            async with db.Session() as session:
                user = BotUser(
                    telegram_id=910003, full_name="Buyer", role="user", referral_code="REF910003"
                )
                session.add(user)
                await session.flush()
                svc = UserService(
                    bot_user_id=user.id,
                    pg_username="u_addon_timeout",
                    pg_user_id=501,
                )
                pack = ServiceAddonPack(
                    name="10GB Extra",
                    owner_reseller_id=None,
                    plan_id=None,
                    kind="volume",
                    amount=10,
                    price=50_000,
                    is_active=True,
                )
                session.add_all([svc, pack])
                await session.flush()
                order = Order(
                    user_id=user.id,
                    service_id=svc.id,
                    amount=50_000,
                    status=OrderStatus.PAID.value,
                    note=format_addon_note(svc.id, pack.id, kind="volume", amount=10),
                )
                session.add(order)
                await session.commit()

                with patch(
                    "app.services.service_addons._apply_pack_to_service",
                    new=AsyncMock(side_effect=PanelWriteUnknown("timeout")),
                ):
                    with pytest.raises(RenewalPendingReview):
                        await apply_service_addon(session, order)

                await session.refresh(order)
                assert order.status == OrderStatus.DELIVERING.value
                assert order.service_mutation_pending is True

    asyncio.run(_run())
