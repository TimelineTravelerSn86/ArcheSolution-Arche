"""arche.limits: say no, fairly. Rate limits by rule and key, with a bounded memory."""

from arche.limits import laws
from arche.limits._meta import NAME, VERSION
from arche.limits.api import LimitsApi
from arche.limits.errors import (
    LimitsError,
    RateLimitedError,
    RuleConflictError,
    UnknownRuleError,
)
from arche.limits.models import Decision, LimitsStatus, Rule, parse_overrides
from arche.limits.properties import LimitsConfig
from arche.limits.protocols import LimitsProtocol, LimitsSettings
from arche.limits.service import LimitsService

__version__ = VERSION

__all__ = [
    "NAME",
    "Decision",
    "LimitsApi",
    "LimitsConfig",
    "LimitsError",
    "LimitsProtocol",
    "LimitsService",
    "LimitsSettings",
    "LimitsStatus",
    "RateLimitedError",
    "Rule",
    "RuleConflictError",
    "UnknownRuleError",
    "laws",
    "parse_overrides",
]
