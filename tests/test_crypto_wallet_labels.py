"""Crypto wallets are picked by asset and network; the address shows only after the pick."""

from __future__ import annotations

import json
import unittest

from app.services.payment_destinations import (
    KEY_CRYPTO,
    crypto_wallet_labels,
    destination_picker_rows,
    inline_picker_markup,
)
from app.services.wallet_topup import topup_options

TON_ADDRESS = "UQBexampleTonAddress0000000000000000000000007LB6_E"
TRX_ADDRESS = "TQn9Y2khEsLJW1ChVWFMSMeRDow5KcbLSE9eAsJ"


def _wallet(wallet_id: str, asset: str, network: str, address: str) -> dict:
    return {"id": wallet_id, "asset": asset, "network": network, "address": address, "enabled": True}


WALLETS = [
    _wallet("w1", "TON", "TON", TON_ADDRESS),
    _wallet("w2", "TRX", "TRC20", TRX_ADDRESS),
]


class CryptoWalletLabelTests(unittest.TestCase):
    def test_label_is_asset_and_network(self) -> None:
        self.assertEqual(crypto_wallet_labels(WALLETS), ["TON · TON", "TRX · TRC20"])

    def test_wallets_sharing_asset_and_network_are_numbered(self) -> None:
        wallets = [*WALLETS, _wallet("w3", "TRX", "TRC20", "TOtherTrxAddress000000000000000ZZZ")]
        self.assertEqual(crypto_wallet_labels(wallets), ["TON · TON", "TRX · TRC20 (۱)", "TRX · TRC20 (۲)"])

    def test_bot_picker_buttons_carry_no_part_of_the_address(self) -> None:
        rows = destination_picker_rows("crypto", WALLETS, order_id=0, prefix="wtop")
        labels = [label for row in rows for label, _cb in row]
        self.assertEqual(labels, ["💎 TON · TON", "💎 TRX · TRC20"])
        for label in labels:
            self.assertNotIn("…", label)
            self.assertNotIn("7LB6_E", label)
            self.assertNotIn("E9eAsJ", label)
        self.assertEqual([cb for row in rows for _label, cb in row], ["wtop:crypto:0:w1", "wtop:crypto:0:w2"])

    def test_bot_picker_markup_uses_the_same_labels(self) -> None:
        markup = inline_picker_markup("crypto", WALLETS, order_id=5, prefix="pay", ui={})
        self.assertEqual([row[0].text for row in markup.inline_keyboard], ["💎 TON · TON", "💎 TRX · TRC20"])

    def test_card_buttons_are_unchanged(self) -> None:
        rows = destination_picker_rows(
            "card", [{"id": "c1", "number": "6037991111111234", "holder": "Ali"}], order_id=0, prefix="wtop"
        )
        self.assertEqual(rows[0][0][0], "💳 …1234 (Ali)")

    def test_mini_app_choices_carry_no_part_of_the_address(self) -> None:
        ui = {"pay_crypto_enabled": "1", KEY_CRYPTO: json.dumps(WALLETS)}
        crypto = next(m for m in topup_options(ui)["methods"] if m["key"] == "crypto")
        self.assertEqual(crypto["choices"], [{"id": "w1", "label": "TON · TON"}, {"id": "w2", "label": "TRX · TRC20"}])


if __name__ == "__main__":
    unittest.main()
