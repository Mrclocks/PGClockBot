"""pgclock proxy: outbound proxy routes from the server terminal.

The address is read from stdin rather than argv, so a proxy password never shows in the process
list or shell history. Like ``ssl``, these commands do not restart the service; the server menu
restarts it once afterwards.
"""

from __future__ import annotations

import sys

from app.cli.context import CliContext
from app.cli.output import CliError, header, info, kv, ok
from app.services.outbound_proxy import ROUTE_ENV_KEYS, ProxyRoute, ProxyUrlError, route_status
from app.services.outbound_proxy_settings import save_route_proxies

ROUTE_CHOICES = tuple(route.value for route in ProxyRoute)
INVALID_ADDRESS_EXIT = 2
INVALID_ADDRESS_TEXT = "Invalid proxy address: use socks5://host:port or http://host:port (optionally user:pass@)"
RESTART_HINT = "Restart the service to apply (the server menu does this for you)."


def cmd_proxy_status(ctx: CliContext) -> int:
    header("proxy")
    for route in ProxyRoute:
        status = route_status(route)
        shown = {"proxy": status.proxy_display, "invalid": "invalid address (connecting directly)"}
        kv(f"{route.value} ({ROUTE_ENV_KEYS[route]})", shown.get(status.mode, "direct"))
    return 0


def _read_address() -> str:
    if sys.stdin.isatty():
        info("Proxy address (socks5://host:port or http://host:port):")
    return sys.stdin.readline().strip()


def cmd_proxy_set(ctx: CliContext, *, route: str) -> int:
    try:
        targets = save_route_proxies({ProxyRoute(route): _read_address()})
    except ProxyUrlError:
        raise CliError(INVALID_ADDRESS_TEXT, code=INVALID_ADDRESS_EXIT) from None
    target = targets[ProxyRoute(route)]
    ok(f"{route}: {target.display if target else 'direct'}")
    info(RESTART_HINT)
    return 0


def cmd_proxy_clear(ctx: CliContext, *, route: str) -> int:
    routes = list(ProxyRoute) if route == "all" else [ProxyRoute(route)]
    save_route_proxies({item: "" for item in routes})
    ok(f"{route}: direct")
    info(RESTART_HINT)
    return 0
