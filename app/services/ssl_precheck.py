"""Whether a Let's Encrypt certificate for a domain can be issued here, checked before trying.

certbot fails after a minute with an error that hides the cause; the usual causes (DNS points
elsewhere, something else holds port 80, certbot missing) are visible up front. Each check carries
a stable ``code`` and its values so the server script can word it in English and the panel in
Persian. Nothing here writes anything.
"""

from __future__ import annotations

import socket
from dataclasses import dataclass, field
from typing import Any

from app.services.ssl_certs import certbot_available, is_valid_domain, normalize_domain, port_in_use

OK = "ok"
WARN = "warn"
FAIL = "fail"
DNS_TIMEOUT_SEC = 5.0
ACME_PORT = 80


@dataclass(frozen=True, slots=True)
class PrecheckItem:
    level: str
    code: str
    params: dict[str, Any] = field(default_factory=dict)


def resolve_host(host: str) -> set[str]:
    """Every address ``host`` resolves to; empty when it does not resolve. Blocking."""
    previous = socket.getdefaulttimeout()
    socket.setdefaulttimeout(DNS_TIMEOUT_SEC)
    try:
        return {str(info[4][0]) for info in socket.getaddrinfo(host, None)}
    except OSError:
        return set()
    finally:
        socket.setdefaulttimeout(previous)


def _dns_item(domain: str, server_ip: str) -> PrecheckItem:
    addresses = sorted(resolve_host(domain))
    params = {"domain": domain, "server_ip": server_ip, "addresses": addresses}
    if not addresses:
        return PrecheckItem(FAIL, "dns_missing", params)
    if not server_ip:
        return PrecheckItem(WARN, "dns_unverified", params)
    if server_ip in addresses:
        return PrecheckItem(OK, "dns_ok", params)
    return PrecheckItem(FAIL, "dns_elsewhere", params)


def precheck_domain(domain: str, *, server_ip: str) -> list[PrecheckItem]:
    """The checks for issuing ``domain`` on this server. Blocking (DNS): run it in a thread."""
    name = normalize_domain(domain)
    if not is_valid_domain(name):
        return [PrecheckItem(FAIL, "domain_invalid", {"domain": name})]
    port = {"port": ACME_PORT}
    return [
        _dns_item(name, server_ip),
        PrecheckItem(FAIL, "port_busy", port) if port_in_use(ACME_PORT) else PrecheckItem(OK, "port_free", port),
        PrecheckItem(OK, "certbot_ok") if certbot_available() else PrecheckItem(WARN, "certbot_missing"),
    ]


def can_issue(items: list[PrecheckItem]) -> bool:
    return not any(item.level == FAIL for item in items)
