"""Follow a selected config across PasarGuard's upgrade from 5 to 6.

PasarGuard 6 writes the mKCP and multiplex settings of an unchanged host in a new shape, so the content key of its
config changes. Only the key is stored, so the way back is to write each current config as PasarGuard 5 did and
compare the keys. An equal key proves it is the same config; anything less leaves the choice to the owner.
"""

from __future__ import annotations

from collections.abc import Iterator
from itertools import islice
from typing import Any

from app.services.connection_monitor_native import nested_outbound
from app.services.connection_monitor_subscription import config_key, serialized_outbound, subscription_entries

# Old shapes tried in one round. It bounds the work when a large catalog uses multiplex on every config.
MAX_OLD_SHAPES = 10_000
# PasarGuard 6 raises every multiplex concurrency from 0 to 128 to this number, so the old one is searched for.
RAISED_CONCURRENCY = 128
# Receive and send buffers PasarGuard 5 wrote: its default, then the values an operator is likely to have typed.
KCP_BUFFERS = (2, 1, 4, 5, 8, 16)


def _without_empty(values: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


def _old_concurrency(current: object) -> tuple[int | None, ...]:
    if current == RAISED_CONCURRENCY:
        return (None, *range(1, RAISED_CONCURRENCY + 1))
    return (current,) if type(current) is int and current > RAISED_CONCURRENCY else (-1,)


def _old_multiplex(outbound: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """PasarGuard 5 kept multiplex beside the protocol settings; 6 keeps it inside them."""
    settings = outbound.get("settings")
    servers = settings.get("vnext") if isinstance(settings, dict) else None
    server = servers[0] if isinstance(servers, list) and len(servers) == 1 and isinstance(servers[0], dict) else {}
    users = server.get("users")
    user = users[0] if isinstance(users, list) and len(users) == 1 and isinstance(users[0], dict) else {}
    multiplex = user.get("multiplex")
    if not isinstance(multiplex, dict):
        return
    bare = {key: value for key, value in user.items() if key != "multiplex"}
    plain = {**outbound, "settings": {**settings, "vnext": [{**server, "users": [bare]}]}}
    xudp = multiplex.get("xudpMaxInnerConns")
    for concurrency in _old_concurrency(multiplex.get("maxInnerConns")):
        for xudp_concurrency in ((xudp,) if xudp else (None, -1)):
            yield {**plain, "mux": _without_empty({
                "enabled": True, "concurrency": concurrency, "xudpConcurrency": xudp_concurrency,
                "xudpProxyUDP443": multiplex.get("xudpProxyUDP443"),
            })}


def _old_kcp(outbound: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """PasarGuard 5 wrote buffers and ``congestion`` where 6 writes a congestion window."""
    stream = outbound.get("streamSettings")
    kcp = stream.get("kcpSettings") if isinstance(stream, dict) else None
    if not isinstance(kcp, dict) or "cwndMultiplier" not in kcp:
        return
    kept = {key: value for key, value in kcp.items() if key not in ("cwndMultiplier", "maxSendingWindow")}
    for congestion in ({}, {"congestion": True}):
        for read in KCP_BUFFERS:
            for write in KCP_BUFFERS:
                old = {**kept, **congestion, "readBufferSize": read, "writeBufferSize": write}
                yield {**outbound, "streamSettings": {**stream, "kcpSettings": old}}


def _old_shapes(outbound: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Every way PasarGuard 5 may have written ``outbound``; nothing when 6 did not change its shape."""
    yield from _old_kcp(outbound)
    for without_multiplex in _old_multiplex(outbound):
        yield without_multiplex
        yield from _old_kcp(without_multiplex)


def _old_keys(native_configs: list[dict[str, Any]], current_keys: list[str]) -> Iterator[tuple[str, str]]:
    for config, current in zip(native_configs, current_keys, strict=True):
        for shape in _old_shapes(nested_outbound(config["outbounds"][0])):
            yield config_key(config.get("remarks", ""), serialized_outbound(shape)), current


def upgraded_config_keys(*, native_configs: list[dict[str, Any]], selected_keys: tuple[str, ...]) -> dict[str, str]:
    """Selected key -> key of the same config today, for selections PasarGuard 6 renamed.

    Left out: a key that is still there, one that two current configs could have had, and a config already selected.
    """
    current_keys = [entry.config_key for entry in subscription_entries(native_configs)]
    missing = set(selected_keys) - set(current_keys)
    if not missing:
        return {}
    found: dict[str, set[str]] = {}
    for old, current in islice(_old_keys(native_configs, current_keys), MAX_OLD_SHAPES):
        if old in missing:
            found.setdefault(old, set()).add(current)
    renamed = {old: next(iter(keys)) for old, keys in found.items() if len(keys) == 1}
    targets = list(renamed.values())
    return {old: new for old, new in renamed.items() if new not in selected_keys and targets.count(new) == 1}
