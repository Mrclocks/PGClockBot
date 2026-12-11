"""pgclock ssl: the panel certificate from the server terminal.

Thin wrappers over ``ssl_certs`` (the same code the web panel runs). None of them restarts the
service: the server script restarts it once afterwards, so the new certificate is served at once.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.cli.context import CliContext
from app.cli.output import CliError, err, header, info, kv, ok, terminal_text, warn

BLOCKED_EXIT = 3

PRECHECK_TEXT: dict[str, str] = {
    "domain_invalid": "{domain} is not a valid domain name",
    "dns_missing": "{domain} does not resolve: add a DNS A record pointing to {server_ip}",
    "dns_unverified": "{domain} resolves to {addresses}; this server's public IP could not be detected",
    "dns_ok": "{domain} points to this server ({server_ip})",
    "dns_elsewhere": "{domain} points to {addresses}, not this server ({server_ip}): "
                     "fix the A record and wait for DNS to update",
    "port_busy": "Port {port} is used by another program (nginx, apache, ...): stop it while issuing",
    "port_free": "Port {port} is free for the Let's Encrypt check",
    "certbot_ok": "certbot is installed",
    "certbot_missing": "certbot is not installed (the server menu installs it before issuing)",
}


def _value(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value) or "nothing"
    return str(value or "unknown")


def precheck_line(code: str, params: dict[str, Any]) -> str:
    template = PRECHECK_TEXT.get(code, code)
    try:
        return template.format(**{key: _value(value) for key, value in params.items()})
    except (KeyError, IndexError):
        return code


def _days_left(expires_at: datetime | None) -> str:
    if expires_at is None:
        return "unknown"
    days = (expires_at - datetime.now(timezone.utc)).days
    return f"{days} (expired)" if days < 0 else str(days)


def cmd_ssl_status(ctx: CliContext) -> int:
    header("ssl")
    from app.config import get_settings
    from app.services.ssl_certs import cert_status, certificate_expiry

    status = cert_status()
    settings = get_settings()
    kv("https", "on" if status.get("ssl_enabled") else "off")
    kv("mode", status.get("mode") or "none")
    kv("domain", status.get("domain") or "-")
    kv("address", status.get("public_https") or "-")
    if status.get("has_cert"):
        kv("expires", status.get("expires_at") or "unknown")
        kv("days left", _days_left(certificate_expiry()))
    kv("certificate", status.get("cert_path"))
    kv("private key", status.get("key_path"))
    kv("paths from", ".env" if status.get("paths_source") == "env" else "data/certs (default)")
    kv("SSL_CERTFILE", settings.ssl_certfile or "(not set)")
    kv("SSL_KEYFILE", settings.ssl_keyfile or "(not set)")
    kv("SSL_DOMAIN", settings.ssl_domain or "(not set)")
    kv("auto renew", "on" if status.get("auto_renew") else "off")
    kv("last renewal", status.get("renewed_at") or "-")
    kv("certbot", status.get("certbot_path") or "not installed")
    if status.get("renew_error"):
        warn(f"last renewal failed: {terminal_text(status['renew_error'])}")
    return 0


def _print_precheck(domain: str) -> bool:
    from app.services.setup_wizard import detect_server_ip
    from app.services.ssl_precheck import FAIL, OK, can_issue, precheck_domain

    items = precheck_domain(domain, server_ip=detect_server_ip())
    for item in items:
        line = precheck_line(item.code, item.params)
        if item.level == OK:
            ok(line)
        elif item.level == FAIL:
            err(line)
        else:
            warn(line)
    return can_issue(items)


def cmd_ssl_check(ctx: CliContext, *, domain: str) -> int:
    header("ssl check")
    return 0 if _print_precheck(domain) else BLOCKED_EXIT


def _report(result: dict[str, Any], *, what: str) -> int:
    if not result.get("ok"):
        raise CliError(f"{what} failed: {terminal_text(result.get('error') or 'unknown error')}")
    from app.config import get_settings

    settings = get_settings()
    ok(f"{what} done")
    kv("address", result.get("public_https") or "-")
    kv("expires", result.get("expires_at") or "unknown")
    kv("SSL_CERTFILE", settings.ssl_certfile or "(not set)")
    kv("SSL_KEYFILE", settings.ssl_keyfile or "(not set)")
    return 0


def cmd_ssl_issue(ctx: CliContext, *, domain: str, email: str) -> int:
    header("ssl issue")
    if "@" not in email or "." not in email.rsplit("@", 1)[-1]:
        raise CliError("Enter a valid email for Let's Encrypt.")
    if not _print_precheck(domain):
        raise CliError("Fix the problems above, then try again.", code=BLOCKED_EXIT)
    from app.services.ssl_certs import issue_or_renew

    info("Requesting the certificate (up to two minutes)...")
    return _report(issue_or_renew(domain=domain, email=email, enable=True, restart=False), what="Certificate")


def cmd_ssl_renew(ctx: CliContext) -> int:
    header("ssl renew")
    from app.services.ssl_certs import issue_or_renew, read_meta, separate_miniapp_domain
    from app.services.ssl_renewal import managed_domain

    meta = read_meta()
    domain = managed_domain(meta)
    if not domain:
        raise CliError("No Let's Encrypt certificate is active; issue one for a domain first.")
    info(f"Renewing the certificate of {domain}...")
    result = issue_or_renew(
        domain=domain, email=str(meta.get("email") or ""), force=True, enable=True, restart=False,
        miniapp_domain=separate_miniapp_domain(meta),
    )
    return _report(result, what="Renewal")


def cmd_ssl_ip(ctx: CliContext, *, ip: str = "") -> int:
    header("ssl ip")
    from app.services.ssl_certs import issue_self_signed_ip, is_valid_ipv4

    if ip and not is_valid_ipv4(ip):
        raise CliError(f"{ip} is not an IPv4 address.")
    warn("Browsers show a warning for this temporary certificate.")
    return _report(issue_self_signed_ip(ip or None, enable=True, restart=False), what="Temporary certificate")


def cmd_ssl_disable(ctx: CliContext) -> int:
    header("ssl disable")
    from app.services.ssl_certs import disable_https

    result = disable_https(restart=False)
    if not result.get("ok"):
        raise CliError(f"Could not turn HTTPS off: {terminal_text(result.get('error') or 'unknown error')}")
    ok("HTTPS is off; the panel answers on http:// after the restart")
    return 0
