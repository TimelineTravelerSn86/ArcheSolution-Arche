"""Behavioural laws of the logging contract (see ``arche.core.laws``)."""

from __future__ import annotations

from typing import Any

from arche.core import conformance, law
from arche.logging.protocols import LoggerProtocol


@law(LoggerProtocol)
def children_and_bound_loggers_are_loggers(service: Any) -> None:
    """Deriving a logger gives a logger, so ``log.child(...).bind(...)`` always works."""
    for derived in (service.child("laws"), service.bind(law="check")):
        problems = conformance(LoggerProtocol, derived)
        assert not problems, "; ".join(str(p) for p in problems)
