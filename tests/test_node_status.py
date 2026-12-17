"""Node health on the dashboards: nodes an admin disabled are counted apart and never read as a connection failure."""

from __future__ import annotations

import unittest

from app.services.home_overview import _summarize_nodes
from app.services.node_status import node_status_kind, summarize_node_kinds
from app.services.node_traffic import build_nodes_overview
from app.services.pg_overview_view import overview_view


def panel_nodes(*, connected: int = 0, offline: int = 0, disabled: int = 0) -> list[dict]:
    statuses = ["connected"] * connected + ["error"] * offline + ["disabled"] * disabled
    return [{"id": i + 1, "name": f"node-{i + 1}", "status": st} for i, st in enumerate(statuses)]


class NodeStatusKindTests(unittest.TestCase):
    def test_disabled_is_its_own_kind_not_an_error(self) -> None:
        self.assertEqual(node_status_kind("disabled"), "disabled")
        self.assertEqual(node_status_kind(" Disabled "), "disabled")

    def test_connection_states_keep_their_tones(self) -> None:
        self.assertEqual(node_status_kind("connected"), "ok")
        self.assertEqual(node_status_kind("connecting"), "warn")
        self.assertEqual(node_status_kind("offline"), "err")
        self.assertEqual(node_status_kind("error"), "err")
        self.assertEqual(node_status_kind("disconnected"), "err")
        self.assertEqual(node_status_kind(""), "neutral")
        self.assertEqual(node_status_kind(None), "neutral")

    def test_overall_ignores_disabled_nodes(self) -> None:
        self.assertEqual(summarize_node_kinds(["ok", "disabled"]).overall, "ok")
        self.assertEqual(summarize_node_kinds(["disabled", "disabled"]).overall, "neutral")
        self.assertEqual(summarize_node_kinds(["ok", "err", "disabled"]).overall, "err")
        self.assertEqual(summarize_node_kinds([]).overall, "neutral")


class HomeNodeSummaryTests(unittest.TestCase):
    def test_disabled_nodes_do_not_make_healthy_active_nodes_red(self) -> None:
        summary = _summarize_nodes(panel_nodes(connected=10, disabled=5))
        self.assertEqual(summary["overall"], "ok")
        self.assertEqual((summary["connected"], summary["active"]), (10, 10))
        self.assertEqual((summary["disabled"], summary["total"], summary["error_count"]), (5, 15, 0))

    def test_a_real_outage_is_still_reported_with_active_counts(self) -> None:
        summary = _summarize_nodes(panel_nodes(connected=9, offline=1, disabled=5))
        self.assertEqual(summary["overall"], "err")
        self.assertEqual((summary["connected"], summary["active"]), (9, 10))
        self.assertEqual((summary["error_count"], summary["disabled"]), (1, 5))

    def test_all_nodes_disabled_is_neutral(self) -> None:
        summary = _summarize_nodes(panel_nodes(disabled=15))
        self.assertEqual(summary["overall"], "neutral")
        self.assertEqual((summary["active"], summary["disabled"], summary["error_count"]), (0, 15, 0))

    def test_all_nodes_connected_is_healthy(self) -> None:
        summary = _summarize_nodes(panel_nodes(connected=15))
        self.assertEqual(summary["overall"], "ok")
        self.assertEqual((summary["connected"], summary["active"], summary["disabled"]), (15, 15, 0))


class PgOverviewNodeTests(unittest.TestCase):
    def view_for(self, nodes: list[dict]) -> dict:
        cards = build_nodes_overview(nodes, None)["nodes"]
        return overview_view(owner=True, system_stats={}, user_stats=None, nodes=cards)

    def test_disabled_node_card_is_neutral(self) -> None:
        card = build_nodes_overview(panel_nodes(disabled=1), None)["nodes"][0]
        self.assertEqual(card["status_kind"], "disabled")

    def test_disabled_nodes_are_left_out_of_the_overview_health(self) -> None:
        view = self.view_for(panel_nodes(connected=10, disabled=5))
        self.assertEqual((view["nodes_connected"], view["nodes_total"], view["nodes_disabled"]), (10, 10, 5))
        self.assertEqual(view["nodes_state"], "ok")

    def test_overview_still_flags_a_real_outage(self) -> None:
        view = self.view_for(panel_nodes(connected=9, offline=1, disabled=5))
        self.assertEqual((view["nodes_connected"], view["nodes_total"]), (9, 10))
        self.assertEqual(view["nodes_state"], "warn")

    def test_overview_with_every_node_disabled_is_neutral(self) -> None:
        view = self.view_for(panel_nodes(disabled=15))
        self.assertEqual((view["nodes_total"], view["nodes_disabled"], view["nodes_state"]), (0, 15, "neutral"))


if __name__ == "__main__":
    unittest.main()
