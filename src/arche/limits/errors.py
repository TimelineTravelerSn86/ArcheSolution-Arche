"""Failures of arche.limits: catch LimitsError to catch them all."""

from __future__ import annotations

import math

from arche.limits.models import Decision


class LimitsError(Exception):
    """Base class of every error raised by arche.limits."""


class UnknownRuleError(LimitsError, LookupError):
    """A rule that was never defined. Never answered with a silent yes."""


class RuleConflictError(LimitsError):
    """Two definitions of one rule that disagree."""


class RateLimitedError(LimitsError):
    """Refused: the allowance is used up. ``decision`` says when to come back."""

    def __init__(self, rule: str, decision: Decision) -> None:
        wait = max(1, math.ceil(decision.retry_after))
        super().__init__(f"too many requests ({rule}): try again in {wait}s")
        self.rule = rule
        self.decision = decision
