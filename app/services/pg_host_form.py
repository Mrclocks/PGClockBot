"""Editing a PasarGuard host without losing the settings the form does not show.

``PUT /api/host/{id}`` replaces the whole host: a field left out of the request is reset. An edit
therefore starts from the host as PasarGuard returned it and lays the changed fields on top.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# PasarGuard answers with these names but reads the other ones.
_XRAY_MUX_WRITE_NAMES = {"xudpConcurrency": "xudp_concurrency", "xudpProxyUDP443": "xudp_proxy_udp_443"}


def _writable_mux(mux: Any) -> Any:
    xray = mux.get("xray") if isinstance(mux, Mapping) else None
    if not isinstance(xray, Mapping):
        return mux
    return {**mux, "xray": {_XRAY_MUX_WRITE_NAMES.get(key, key): value for key, value in xray.items()}}


def host_edit_payload(current: Mapping[str, Any], changes: Mapping[str, Any]) -> dict[str, Any]:
    """The full host to send back: ``current`` with ``changes`` on top."""
    payload = {key: value for key, value in current.items() if key != "id"}
    if "mux_settings" in payload:
        payload["mux_settings"] = _writable_mux(payload["mux_settings"])
    payload.update(changes)
    return payload
