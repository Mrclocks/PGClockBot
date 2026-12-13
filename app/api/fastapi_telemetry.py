"""Keep FastAPI's built-in OpenTelemetry instrumentation off for the panel app.

PGClockBot exports no traces, metrics or logs. Recent FastAPI releases instrument every request
with OpenTelemetry on their own, and FastAPI 0.165.1 calls OpenTelemetry 1.46's logger API with
an older signature, so every web panel and Mini App request failed with a ``TypeError``.
Turning the instrumentation off removes that dependency on a matching pair of versions.
Older FastAPI releases have no ``telemetry`` option and are built exactly as before, so a
server still on the previous packages starts unchanged.
"""

from __future__ import annotations

import inspect
from typing import Any

from fastapi import FastAPI

TELEMETRY_OFF: dict[str, bool] = {
    "tracing": False,
    "metrics": False,
    "logs": False,
    "auto_configure": False,
}


def telemetry_options() -> dict[str, Any]:
    """``FastAPI(...)`` keyword arguments that switch its own telemetry off, when it has any."""
    if "telemetry" not in inspect.signature(FastAPI.__init__).parameters:
        return {}
    return {"telemetry": dict(TELEMETRY_OFF)}
