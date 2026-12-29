"""Provider registry."""

from __future__ import annotations

from app.services.payment_providers.abangateway import AbanGatewayAdapter
from app.services.payment_providers.aqayepardakht import AqayepardakhtAdapter
from app.services.payment_providers.atlaspay import AtlasPayAdapter
from app.services.payment_providers.base import PspAdapter
from app.services.payment_providers.blupal import BluPalAdapter
from app.services.payment_providers.cubepay import CubePayAdapter
from app.services.payment_providers.mock_psp import MockPspAdapter
from app.services.payment_providers.nowpayments import NowPaymentsAdapter
from app.services.payment_providers.sunpay import SunPayAdapter
from app.services.payment_providers.tetraminator import TetraminatorAdapter
from app.services.payment_providers.tonpays import TonPaysAdapter, verify_tonpays_webhook
from app.services.payment_providers.variza import VarizaAdapter
from app.services.payment_providers.zarinpal import ZarinpalAdapter


def get_psp_adapter(provider: str, *, ui: dict, public_base_url: str) -> PspAdapter:
    name = (provider or "mock").strip().lower()
    if name in {"", "mock"}:
        return MockPspAdapter(public_base_url=public_base_url)
    if name == "atlaspay":
        return AtlasPayAdapter(api_key=str(ui.get("psp_merchant_id") or ""), payload=ui.get("atlas_payload"))
    if name == "blupal":
        return BluPalAdapter(api_key=str(ui.get("psp_merchant_id") or ""))
    if name == "zarinpal":
        return ZarinpalAdapter(
            merchant_id=str(ui.get("psp_merchant_id") or ""),
            sandbox=str(ui.get("psp_sandbox") or "1") in {"1", "true", "yes", "on"},
        )
    if name == "aqayepardakht":
        return AqayepardakhtAdapter(
            pin=str(ui.get("psp_merchant_id") or ""),
            sandbox=str(ui.get("psp_sandbox") or "0") in {"1", "true", "yes", "on"},
        )
    if name == "abangateway":
        return AbanGatewayAdapter(api_key=str(ui.get("psp_merchant_id") or ""))
    if name == "sunpay":
        # Credential reuses psp_merchant_id (مرچنت/کلید API); PAY_URL is psp_pay_url.
        # validate_sunpay_pay_url runs inside the adapter (https-only, no private hosts).
        return SunPayAdapter(
            api_key=str(ui.get("psp_merchant_id") or ""),
            pay_url=str(ui.get("psp_pay_url") or ""),
            request_method=str(ui.get("psp_sunpay_request_method") or "GET"),
        )
    if name == "tetraminator":
        return TetraminatorAdapter(api_key=str(ui.get("psp_merchant_id") or ""))
    if name == "nowpayments":
        return NowPaymentsAdapter(api_key=str(ui.get("psp_merchant_id") or ""))
    if name == "cubepay":
        return CubePayAdapter(api_token=str(ui.get("psp_merchant_id") or ""))
    if name == "variza":
        return VarizaAdapter(
            api_token=str(ui.get("psp_merchant_id") or ""),
            webhook_secret=str(ui.get("variza_webhook_secret") or ""),
        )
    if name == "tonpays":
        return TonPaysAdapter(
            legacy=ui.get("tonpays_version") == "1",
            api_key=str(ui.get("psp_merchant_id") or ""),
            webhook_secret=str(ui.get("tonpays_webhook_secret") or ""),
        )
    raise ValueError(f"unknown psp provider: {name}")


# ``verify_tonpays_webhook`` is a re-export: callers import it from this package
# (settlement_pages, tests) without reaching into the tonpays module.
__all__ = [
    "TonPaysAdapter",
    "get_psp_adapter",
    "verify_tonpays_webhook",
]
