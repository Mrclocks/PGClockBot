"""Saving outbound proxy addresses: the one write path for the web panel, the CLI and the installer.

Addresses live in ``.env`` because the bot needs them before it can reach Telegram or the database
settings; they take effect when the service restarts.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from app.services.outbound_proxy import (
    ROUTE_ENV_KEYS,
    ProxyRoute,
    ProxyTarget,
    ProxyUrlError,
    configured_proxy,
    parse_proxy_url,
)
from app.services.setup_wizard import update_env_keys


def save_route_proxies(addresses: Mapping[ProxyRoute, str]) -> dict[ProxyRoute, ProxyTarget | None]:
    """Validate every address first, then write them all; an empty address means direct.

    Raises ``ProxyUrlError`` before anything is written, so one bad field never leaves the routes
    half saved. Stored addresses are normalized (``socks5h``, percent-encoded credentials) so the
    ``.env`` quoting can never be broken by a password.
    """
    targets = {ProxyRoute(route): parse_proxy_url(raw) for route, raw in addresses.items()}
    update_env_keys({ROUTE_ENV_KEYS[route]: target.env_value if target else "" for route, target in targets.items()})
    return targets


@dataclass(frozen=True, slots=True)
class RouteChoice:
    """One route as an admin left it in a form: on or off, and a new address or blank to keep."""

    enabled: bool
    address: str = ""


def _address_for(route: ProxyRoute, choice: RouteChoice) -> str:
    if not choice.enabled:
        return ""
    if choice.address.strip():
        return choice.address
    current = configured_proxy(route)
    if current is None:
        raise ProxyUrlError("برای مسیری که روشن است، آدرس پروکسی را وارد کنید")
    return current.env_value


def save_route_choices(choices: Mapping[ProxyRoute, RouteChoice]) -> dict[ProxyRoute, ProxyTarget | None]:
    """Save form choices; a blank address keeps the saved one, so a password is never sent back to the form."""
    return save_route_proxies({route: _address_for(route, choice) for route, choice in choices.items()})
