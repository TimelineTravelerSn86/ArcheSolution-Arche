"""Turn the engine's health report into an HTTP answer (framework-free)."""

from __future__ import annotations

from typing import Any

from arche.core import Status
from arche.engine import HealthReport


def health_payload(report: HealthReport) -> tuple[int, dict[str, Any]]:
    """``(status code, JSON body)``. A degraded app still serves traffic (200); a down one
    answers 503 so load balancers and process managers stop sending it requests."""
    code = 503 if report.status is Status.DOWN else 200
    return code, report.to_dict()
