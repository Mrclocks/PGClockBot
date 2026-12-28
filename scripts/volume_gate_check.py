#!/usr/bin/env python3
"""Volume gate check: every panel write that can give a customer volume says how it is held.

What a shop may give is limited by one check (``hold_volume`` in ``app/services/volume_allocation.py``).
A new code path that writes to the panel without it would sell past the limit unnoticed. This check finds
every call of a client method that can give volume, and fails when:

* the calling function is not listed below, or a listed one no longer makes such a call;
* a gated module no longer uses a hold function or no longer calls ``grant_volume_hold``.

List a new caller under ``GATED`` once it holds the volume first and grants it after the panel answered,
or under ``GIVES_NOTHING`` with the reason why it gives no new volume.

Usage:
    python scripts/volume_gate_check.py
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The client itself defines and wraps these methods.
CLIENT = "app/services/pasarguard.py"
VOLUME_METHODS = frozenset({
    "create_user", "create_user_from_template", "modify_user_by_id", "modify_user_with_template",
    "reset_user_by_id", "set_owner_by_id", "set_owner_in_bulk", "bulk_change_users",
})
HOLD_FUNCTIONS = frozenset({
    "hold_plan_create", "hold_user_change", "hold_usage_reset", "hold_staff_create", "hold_staff_edit", "hold_step",
})
GRANT_FUNCTIONS = frozenset({"grant_volume_hold", "grant_step", "finish_staff_edit"})

# The hold is taken in the same module, before the call.
GATED = frozenset({
    "app/services/bot_user_admin.py::_modify_with_hold",
    "app/services/bot_user_admin.py::_reset_periodic_usage",
    "app/services/orders.py::_write_legacy_renewal",
    "app/services/orders.py::_write_renewal_target",
    "app/services/orders.py::apply_renewal",
    "app/services/orders.py::deliver_order",
    "app/services/panel_accounts.py::renew_account",
    "app/services/payg_gate.py::reset_and_charges",
    "app/services/pg_bulk_runner.py::_panel_call",
    "app/services/pg_user_write.py::_send_new_user",
    "app/services/pg_user_write.py::_write_change",
    "app/services/plan_user_create.py::_send",
    "app/services/service_addons.py::_write_pack",
    "app/services/service_emergency.py::_write_panel",
})
GIVES_NOTHING = {
    "app/services/panel_ownership.py::_give_one": "moves volume that was sold before; the count sees it",
    "app/services/panel_ownership.py::give_users": "moves volume that was sold before; the count sees it",
    "app/services/bot_migration/shop_handover.py::_move": "moves volume that was sold before; the count sees it",
    "app/services/pg_user_owner.py::change_owner": "refuses the admins of shops as the new owner",
    "app/services/service_freeze.py::_apply_resume": "gives back the time and volume the freeze saved",
    "app/services/service_hold_runner.py::_apply_release": "gives back the time and volume the hold saved",
}


def _functions(tree: ast.AST) -> Iterator[ast.FunctionDef | ast.AsyncFunctionDef]:
    """The outermost functions, methods included; a nested one belongs to the function around it."""
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node
        else:
            yield from _functions(node)


def volume_calls(source: str) -> set[str]:
    """Functions that touch a volume-giving client method, called or handed on."""
    return {
        function.name
        for function in _functions(ast.parse(source))
        if any(isinstance(node, ast.Attribute) and node.attr in VOLUME_METHODS for node in ast.walk(function))
    }


def _called_names(source: str) -> set[str]:
    calls = (node.func for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Call))
    return {
        func.id if isinstance(func, ast.Name) else func.attr
        for func in calls if isinstance(func, (ast.Name, ast.Attribute))
    }


def find_problems(sources: dict[str, str], *, gated: frozenset[str], gives_nothing: frozenset[str]) -> list[str]:
    """``sources`` maps repository paths to file contents."""
    found = {f"{path}::{name}" for path, source in sources.items() for name in volume_calls(source)}
    listed = gated | gives_nothing
    problems = [f"{place} writes volume to the panel without a listed hold" for place in sorted(found - listed)]
    problems += [f"{place} is listed but makes no such call any more" for place in sorted(listed - found)]
    for path in sorted({place.split("::")[0] for place in gated & found}):
        called = _called_names(sources[path])
        if not called & HOLD_FUNCTIONS:
            problems.append(f"{path} is listed as gated but takes no hold")
        if not called & GRANT_FUNCTIONS:
            problems.append(f"{path} is listed as gated but never grants its hold")
    return problems


def main() -> int:
    paths = sorted(p for p in (ROOT / "app").rglob("*.py") if p.relative_to(ROOT).as_posix() != CLIENT)
    sources = {p.relative_to(ROOT).as_posix(): p.read_text(encoding="utf-8") for p in paths}
    problems = find_problems(sources, gated=GATED, gives_nothing=frozenset(GIVES_NOTHING))
    for problem in problems:
        print(f"volume gate: {problem}")
    if problems:
        print("See the top of scripts/volume_gate_check.py for what to do.")
        return 1
    print(f"volume gate: {len(GATED) + len(GIVES_NOTHING)} panel writers, all accounted for")
    return 0


if __name__ == "__main__":
    sys.exit(main())
