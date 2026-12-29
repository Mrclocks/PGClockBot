"""The domain of the bot this install was moved from, so the links its customers saved keep opening.

Those links have no port, so they need port 443 and a certificate for that domain. When the panel's own
certificate already names the domain it is used; otherwise the domain gets a certificate of its own, kept in
``data/certs/old-links`` and renewed by the certificate job. Everything here blocks: run it in a thread.
"""

from __future__ import annotations

import json
import logging
import re
import ssl
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.services import ssl_certs
from app.services.ssl_renewal import renewal_due

logger = logging.getLogger(__name__)

EMAIL = re.compile(r"[A-Za-z0-9._%+][A-Za-z0-9._%+-]*@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}")
BAD_DOMAIN = "دامنه نامعتبر است (مثال: bot.example.com)"
BAD_EMAIL = "ایمیل معتبر برای Let's Encrypt لازم است"
NO_CERTBOT = "certbot نصب نشد؛ دوباره امتحان کنید."
NOT_COPIED = "گواهی صادر شد ولی خوانده نشد؛ دوباره امتحان کنید."
RENEWAL_FAILED = "تمدید گواهی دامنهٔ ربات قبلی ناموفق بود؛ پورت ۸۰ و DNS دامنه را بررسی کنید."


def _folder() -> Path:
    return ssl_certs.CERT_DIR / "old-links"


def _own_files() -> tuple[Path, Path]:
    return _folder() / "fullchain.pem", _folder() / "privkey.pem"


def read_domain() -> dict[str, Any]:
    """``domain``, ``email`` and ``error`` of the connected domain; empty when none is connected."""
    try:
        value = json.loads((_folder() / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) and value.get("domain") else {}


def _write(domain: str, email: str, error: str = "") -> None:
    _folder().mkdir(parents=True, exist_ok=True)
    text = json.dumps({"domain": domain, "email": email, "error": error}, ensure_ascii=False)
    (_folder() / "meta.json").write_text(text, encoding="utf-8")


def is_on_panel_certificate(domain: str) -> bool:
    if not domain or not ssl_certs.https_is_active():
        return False
    meta = ssl_certs.read_meta()
    return domain in {ssl_certs.normalize_domain(meta.get("domain") or ""), ssl_certs.separate_miniapp_domain(meta)}


def own_certificate() -> tuple[Path, Path] | None:
    """The domain's own certificate and key, when it needs one and has it."""
    domain = str(read_domain().get("domain") or "")
    files = _own_files()
    if not domain or is_on_panel_certificate(domain) or not all(path.is_file() for path in files):
        return None
    return files


def served_certificate() -> tuple[Path, Path] | None:
    """The files a visitor of the old domain must be answered with; None when it is not connected."""
    if is_on_panel_certificate(str(read_domain().get("domain") or "")):
        return ssl_certs.resolve_cert_paths()
    return own_certificate()


def load_context(files: tuple[Path, Path]) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certfile=str(files[0]), keyfile=str(files[1]))
    return context


def _issue(domain: str, email: str) -> None:
    if not ssl_certs.certbot_available() and not ssl_certs.install_certbot().get("ok"):
        raise ValueError(NO_CERTBOT)
    is_issued, log = ssl_certs._certbot_issue(domain, email)
    if not is_issued:
        logger.warning("certificate of the old bot's domain was not issued: %s", log[-1500:])
        raise ValueError(log[-280:].strip() or RENEWAL_FAILED)
    _folder().mkdir(parents=True, exist_ok=True)
    if not ssl_certs.copy_lineage(domain, *_own_files()):
        raise ValueError(NOT_COPIED)


def connect(domain: str, email: str) -> None:
    """Save the domain with a certificate that names it; ``ValueError`` carries a message for the owner."""
    domain, email = ssl_certs.normalize_domain(domain), email.strip()
    if not ssl_certs.is_valid_domain(domain):
        raise ValueError(BAD_DOMAIN)
    if not is_on_panel_certificate(domain):
        if not EMAIL.fullmatch(email):
            raise ValueError(BAD_EMAIL)
        _issue(domain, email)
    _write(domain, email)


def disconnect() -> None:
    for path in (_folder() / "meta.json", *_own_files()):
        path.unlink(missing_ok=True)


def _expiry() -> datetime | None:
    raw, _is_expired = ssl_certs._parse_expiry(_own_files()[0])
    return datetime.fromisoformat(raw) if raw else None


def renew_if_due(now: datetime | None = None) -> bool:
    """Renew the domain's own certificate close to its end; True when the files changed."""
    state = read_domain()
    if own_certificate() is None or not renewal_due(_expiry(), now or datetime.now(timezone.utc)):
        return False
    if not ssl_certs.claim_job():
        return False
    try:
        _issue(state["domain"], str(state.get("email") or ""))
    except ValueError:
        _write(state["domain"], str(state.get("email") or ""), RENEWAL_FAILED)
        return False
    finally:
        ssl_certs.release_job()
    _write(state["domain"], str(state.get("email") or ""))
    return True
