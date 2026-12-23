"""The contracts of arche.limits: what other modules may depend on."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from arche.limits.models import Decision, LimitsStatus, Rule


@runtime_checkable
class LimitsProtocol(Protocol):
    """Rate limits by rule and key (a rule is "run cells", a key is "this user")."""

    def define(self, rule: str, *, capacity: float, per_second: float) -> None:
        """Declare a rule. Declaring it again the same way is fine; differently, an error."""
        ...

    def acquire(self, rule: str, key: str, cost: float = 1.0) -> Decision:
        """Take ``cost`` from the allowance of ``key``. A refusal takes nothing."""
        ...

    def enforce(self, rule: str, key: str, cost: float = 1.0) -> Decision:
        """``acquire``, but a refusal raises ``RateLimitedError``."""
        ...

    def rules(self) -> tuple[Rule, ...]:
        """The rules as enforced now, with any override applied."""
        ...

    def status(self) -> LimitsStatus: ...


@runtime_checkable
class LimitsSettings(Protocol):
    """The settings this module reserves (missing keys fall back to ``LimitsConfig``)."""

    @property
    def limits_enabled(self) -> bool: ...

    @property
    def limits_max_keys(self) -> int: ...

    @property
    def limits_store(self) -> str: ...

    @property
    def limits_overrides(self) -> str: ...
