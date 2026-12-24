"""Reward forms show only the fields of the chosen type, and each field's hint sits under its box."""

from __future__ import annotations

import unittest
from dataclasses import dataclass, field
from html.parser import HTMLParser
from types import SimpleNamespace
from typing import Any

from jinja2 import ChainableUndefined

from app.api.app import templates
from app.services.cashback_rules import CashbackSettings
from app.services.referral_gift_settings import DEFAULTS

VOID_TAGS = {"input", "br", "img", "hr", "meta", "link", "source", "col", "area", "base", "wbr", "use", "path"}
PLANS = [SimpleNamespace(plan_id=1, name="طلایی"), SimpleNamespace(plan_id=2, name="نقره‌ای")]


@dataclass
class Node:
    tag: str
    attrs: dict[str, str | None]
    parent: Node | None = None
    children: list[Node] = field(default_factory=list)

    def classes(self) -> set[str]:
        return set((self.attrs.get("class") or "").split())

    def ancestors(self) -> list[Node]:
        node, found = self.parent, []
        while node is not None:
            found.append(node)
            node = node.parent
        return found

    def descendants(self) -> list[Node]:
        found: list[Node] = []
        for child in self.children:
            found.append(child)
            found.extend(child.descendants())
        return found


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.root = Node("root", {})
        self._current = self.root

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = Node(tag, dict(attrs), self._current)
        self._current.children.append(node)
        if tag not in VOID_TAGS:
            self._current = node

    def handle_endtag(self, tag: str) -> None:
        node = self._current
        while node is not self.root and node.tag != tag:
            node = node.parent
        if node is not self.root:
            self._current = node.parent


def _tree(html: str) -> Node:
    builder = _TreeBuilder()
    builder.feed(html)
    return builder.root


def _form_of(root: Node, action: str) -> Node:
    forms = [n for n in root.descendants() if n.tag == "form" and n.attrs.get("action") == action]
    if len(forms) != 1:
        raise AssertionError(f"expected one form posting to {action}, found {len(forms)}")
    return forms[0]


def _named(form: Node, name: str) -> list[Node]:
    return [n for n in form.descendants() if n.tag in ("input", "select", "textarea") and n.attrs.get("name") == name]


def _field(control: Node) -> Node:
    return next(n for n in control.ancestors() if n.classes() & {"form-field", "ds-switch"})


def _rule(control: Node) -> tuple[str | None, bool]:
    """The show-when rule that hides the control's field, and whether it starts hidden."""
    for node in [_field(control), *_field(control).ancestors()]:
        if "data-ds-show-when" in node.attrs:
            return node.attrs["data-ds-show-when"], "hidden" in node.attrs
    return None, False


def _env() -> Any:
    return templates.env.overlay(undefined=ChainableUndefined)


def _request(path: str) -> SimpleNamespace:
    return SimpleNamespace(query_params={}, url=SimpleNamespace(path=path), cookies={})


class LoyaltyRewardFormTests(unittest.TestCase):
    def render(self, rewards: list[SimpleNamespace]) -> Node:
        html = _env().get_template("_loyalty_rewards_panel.html").render(
            request=_request("/loyalty"), rewards=rewards, gift_plans=PLANS, csrf_token="t",
            reward_type_labels={"traffic_gb": "ترافیک", "service_plan": "سرویس هدیه",
                                "discount_percent": "تخفیف درصدی"},
        )
        return _tree(html)

    def test_new_reward_shows_amount_plan_and_discount_fields_by_type(self) -> None:
        form = _form_of(self.render([]), "/loyalty/rewards/create")
        amount_rule, amount_hidden = _rule(_named(form, "reward_value")[0])
        self.assertFalse(amount_hidden)
        self.assertIn("traffic_gb", amount_rule)
        self.assertNotIn("service_plan", amount_rule)
        self.assertEqual(_rule(_named(form, "gift_plan_id")[0]), ("#lr-new-type:service_plan", True))
        self.assertEqual(_rule(_named(form, "min_purchase_toman")[0]), ("#lr-new-type:discount_percent", True))

    def test_a_service_reward_edits_its_plan_and_has_no_amount_box(self) -> None:
        reward = SimpleNamespace(id=4, name="سرویس", reward_type="service_plan", reward_value=2, cost_points=50,
                                 is_active=True, sort_order=1)
        form = _form_of(self.render([reward]), "/loyalty/rewards/4/save")
        [plan] = _named(form, "reward_value")
        self.assertEqual(plan.tag, "select")

    def test_hints_sit_under_the_box_like_every_other_form(self) -> None:
        form = _form_of(self.render([]), "/loyalty/rewards/create")
        for name in ("sort_order", "description", "expires_days"):
            children = _field(_named(form, name)[0]).children
            control_at = next(i for i, n in enumerate(children) if n.tag in ("input", "select", "textarea")
                              or "ds-unit" in n.classes())
            hints_at = [i for i, n in enumerate(children) if n.tag == "small"]
            self.assertTrue(hints_at, name)
            self.assertTrue(all(i > control_at for i in hints_at), f"{name}: hint above its box")


class LuckyWheelFormTests(unittest.TestCase):
    def render(self, prizes: list[SimpleNamespace]) -> Node:
        html = _env().get_template("_loyalty_wheel_panel.html").render(
            request=_request("/loyalty"), wheel_prizes=prizes, wheel_spins=[], gift_plans=PLANS, csrf_token="t",
            wheel_prize_type_labels={"none": "بدون جایزه", "traffic_gb": "ترافیک"},
        )
        return _tree(html)

    def test_new_prize_amount_hides_for_types_without_an_amount(self) -> None:
        form = _form_of(self.render([]), "/loyalty/wheel/prizes/create")
        amount_rule, _ = _rule(_named(form, "prize_value")[0])
        self.assertIn("traffic_gb", amount_rule)
        for without_amount in ("none", "service_plan"):
            self.assertNotIn(without_amount, amount_rule.split(":", 1)[1].split(","))
        self.assertEqual(_rule(_named(form, "gift_plan_id")[0]), ("#lw-new-type:service_plan", True))

    def test_an_empty_prize_has_no_amount_field(self) -> None:
        prize = SimpleNamespace(id=6, label="پوچ", prize_type="none", prize_value=0, weight=10, sort_order=1,
                                is_active=True, archived=False)
        form = _form_of(self.render([prize]), "/loyalty/wheel/prizes/6/save")
        self.assertEqual(_named(form, "prize_value"), [])


class CashbackRuleFormTests(unittest.TestCase):
    def render(self, rule: SimpleNamespace) -> Node:
        html = _env().get_template("cashback.html").render(
            request=_request("/cashback"), staff={"role": "admin"}, rules=[rule], gift_plans=PLANS,
            settings=CashbackSettings(True, "best", 24, 0), budget_used=0, csrf_token="t",
        )
        return _tree(html)

    def test_a_service_rule_shows_its_plan_and_hides_amount_and_topup(self) -> None:
        rule = SimpleNamespace(id=3, name="سرویس", mode="service", gift_amount=2, percent_bps=0, fixed_amount=0,
                               events="new", enabled=True)
        form = _form_of(self.render(rule), "/cashback/rules/3")
        self.assertEqual(_rule(_named(form, "gift_plan_id")[0]), ("#cb-mode-3:service", False))
        self.assertEqual(_rule(_named(form, "gift_amount")[0]), ("#cb-mode-3:volume,duration", True))
        self.assertEqual(_rule(_named(form, "event_topup")[0]), ("#cb-mode-3:percent,fixed", True))

    def test_a_percent_rule_offers_the_topup_event(self) -> None:
        rule = SimpleNamespace(id=5, name="درصدی", mode="percent", percent_bps=1000, fixed_amount=0, events="new",
                               enabled=True)
        form = _form_of(self.render(rule), "/cashback/rules/5")
        self.assertEqual(_rule(_named(form, "event_topup")[0]), ("#cb-mode-5:percent,fixed", False))


class InviteGiftFormTests(unittest.TestCase):
    def test_each_side_shows_its_plan_only_for_a_service_gift(self) -> None:
        html = _env().get_template("referral_gifts.html").render(
            request=_request("/referral-gifts"), staff={"role": "admin"}, settings=DEFAULTS, rows=[],
            active_filter="review", filter_cells=[], gift_plans=PLANS, csrf_token="t",
            kind_units={"volume": "گیگابایت", "duration": "روز"}, max_amount={"volume": 500, "duration": 365},
            max_hold_hours=2160, max_expire_days=365, max_monthly_cap=1000, status_labels={}, source_labels={},
            amount_label=str,
        )
        form = _form_of(_tree(html), "/referral-gifts/settings")
        for side in ("inviter", "invitee"):
            self.assertEqual(_rule(_named(form, f"{side}_plan")[0])[0], f"#rg-{side}-kind:service")
            stacks = [n for n in _field(_named(form, f"{side}_plan")[0]).ancestors() if "form-stack" in n.classes()]
            other = "invitee" if side == "inviter" else "inviter"
            self.assertTrue(_named(stacks[0], f"{side}_amount"), "a side's amount and plan stay in one column")
            self.assertFalse(_named(stacks[0], f"{other}_amount"), "the two sides are separate columns")


if __name__ == "__main__":
    unittest.main()
