"""Reasons under a rejection notice: parsing the cancellation list and adding the text safely."""

from __future__ import annotations

import unittest

from app.services.reject_reasons import (
    MAX_REASON_LENGTH,
    MAX_REASONS,
    button_label,
    cancellation_reasons,
    parse_reasons,
    reason_at,
    with_reason,
)

HOSTILE = "<b>رسید</b> & جعلی"


class ReasonParsingTests(unittest.TestCase):
    def test_lines_are_trimmed_deduplicated_and_bounded(self) -> None:
        raw = "  یک  \n\nیک\nدو   سه\n" + "\n".join(f"r{i}" for i in range(20))
        reasons = parse_reasons(raw)
        self.assertEqual(reasons[:2], ["یک", "دو سه"])
        self.assertEqual(len(reasons), MAX_REASONS)
        self.assertEqual(len(parse_reasons("x" * 500)[0]), MAX_REASON_LENGTH)
        for bad in (None, 5, ["a"]):
            self.assertEqual(parse_reasons(bad), [])

    def test_a_number_outside_the_list_is_refused(self) -> None:
        for number in (0, 3, -1, True, "1"):
            with self.subTest(number=number), self.assertRaises(ValueError):
                reason_at(["a", "b"], number)
        self.assertEqual(reason_at(["a", "b"], 2), "b")

    def test_an_emptied_cancellation_list_keeps_the_defaults(self) -> None:
        self.assertTrue(cancellation_reasons({"service_cancel_reject_reasons": " \n "}))

    def test_the_reason_is_escaped_for_html_and_plain_for_entities(self) -> None:
        self.assertIn("&lt;b&gt;رسید&lt;/b&gt; &amp; جعلی", with_reason("body", {}, HOSTILE))
        self.assertIn(HOSTILE, with_reason("body", {"parse_mode": None, "entities": []}, HOSTILE))
        self.assertEqual(with_reason("body", {}, None), "body")
        self.assertLessEqual(len(button_label("ب" * 100)), 40)


if __name__ == "__main__":
    unittest.main()
