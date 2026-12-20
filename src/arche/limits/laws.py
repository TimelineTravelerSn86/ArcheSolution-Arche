"""What every implementation of LimitsProtocol promises beyond its shape."""

from __future__ import annotations

from arche.core import law
from arche.limits.protocols import LimitsProtocol


@law(LimitsProtocol)
def an_unknown_rule_is_refused_never_answered_yes(service: LimitsProtocol) -> None:
    try:
        service.acquire("arche.law.unknown-rule", "probe")
    except LookupError:
        return
    raise AssertionError("a rule that was never defined was answered instead of refused")
