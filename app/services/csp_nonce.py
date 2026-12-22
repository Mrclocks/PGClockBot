"""CSP nonces for the panel's own ``<script>`` tags.

Browsers ignore ``'unsafe-inline'`` once a nonce is present in ``script-src``, so every
inline script of a template needs the request nonce. The nonce is added to the template
*source* when Jinja compiles it, never to the finished page: a ``<script>`` that reaches
the page through data has no nonce and the browser refuses to run it.
"""

from __future__ import annotations

import re
from contextvars import ContextVar

from jinja2 import Environment
from jinja2.ext import Extension
from markupsafe import Markup

_SCRIPT_OPEN_RE = re.compile(r"<script\b[^>]*>", re.IGNORECASE)
_NONCE_ATTR_RE = re.compile(r"\bnonce\s*=", re.IGNORECASE)
_ATTR_GLOBAL = "script_nonce_attr"

# Set by the security-headers middleware. A context variable also reaches macros imported
# without the page context, where ``csp_nonce`` is undefined.
_request_nonce: ContextVar[str] = ContextVar("csp_nonce", default="")


def set_request_nonce(nonce: str) -> None:
    """Remember the nonce of the request being served for the templates it renders."""
    _request_nonce.set(nonce)


def script_nonce_attr() -> Markup:
    """The ``nonce`` attribute for a script tag, or nothing outside a panel request."""
    nonce = _request_nonce.get()
    return Markup(' nonce="{}"').format(nonce) if nonce else Markup("")


def add_nonce_to_script_tags(source: str) -> str:
    """Make every ``<script>`` tag of a template source print the request nonce."""

    def _add(match: re.Match[str]) -> str:
        tag = match.group(0)
        if _NONCE_ATTR_RE.search(tag):
            return tag
        return f"{tag[:-1]}{{{{ {_ATTR_GLOBAL}() }}}}>"

    return _SCRIPT_OPEN_RE.sub(_add, source)


class ScriptNonceExtension(Extension):
    """Jinja extension that nonces the script tags written in the templates themselves."""

    def __init__(self, environment: Environment) -> None:
        super().__init__(environment)
        environment.globals[_ATTR_GLOBAL] = script_nonce_attr

    def preprocess(self, source: str, name: str | None, filename: str | None = None) -> str:
        return add_nonce_to_script_tags(source)
