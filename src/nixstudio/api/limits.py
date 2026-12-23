"""Fair use: how often one person may ask for something expensive.

A rule is charged to the signed-in owner (see ``deps``), so one person cannot use up the
runner for everybody else. A throw-away demo account, which anyone can make, is charged to a
smaller rule of its own (``run.demo``), so making many of them does not multiply the allowance
much; and making one is itself rationed, per client address and for everyone together. Refusals
are ordinary ``429`` answers with ``Retry-After``. The numbers are defaults; an operator changes
them with ``limits_overrides`` (``run=60/60``).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, HTTPException

from arche.hosts.fastapi import Provide
from arche.limits import LimitsProtocol, RateLimitedError, Rule
from nixstudio.api.deps import CurrentUser
from nixstudio.api.errors import http_error_for
from nixstudio.auth import UserKind

RULES = (
    Rule("run", capacity=30, per_second=0.5),  # a cell is evaluated by Nix
    Rule("terminal", capacity=60, per_second=2.0),  # one command line in the shell
    # the same, for a demo account: anyone can make one, so each gets less
    Rule("run.demo", capacity=10, per_second=0.1),
    Rule("terminal.demo", capacity=30, per_second=1.0),
    # starting a demo account: per client address, then for all addresses together
    Rule("demo", capacity=3, per_second=1 / 600),
    Rule("demo.any", capacity=30, per_second=0.05),
)
#: What running a whole notebook costs, in single runs, whatever it holds.
RUN_ALL_COST = 5.0
_DEMO_VARIANTS = frozenset(rule.name for rule in RULES if rule.name.endswith(".demo"))

Limits = Annotated[LimitsProtocol, Provide(LimitsProtocol)]


def charge(limits: LimitsProtocol, rule: str, key: str, cost: float = 1.0) -> None:
    """Charge ``cost`` to ``key``'s allowance for ``rule``, or raise the 429."""
    try:
        limits.enforce(rule, key, cost)
    except RateLimitedError as error:
        status, detail, headers = http_error_for(error)
        raise HTTPException(status_code=status, detail=detail, headers=headers) from error


def rate_limited(rule: str, cost: float = 1.0) -> Any:
    """A route dependency: charge ``cost`` to the caller's allowance for ``rule`` (the
    ``<rule>.demo`` one for a demo account), or 429."""

    async def check(principal: CurrentUser, limits: Limits) -> None:
        demo = f"{rule}.demo"
        chosen = demo if principal.user.kind is UserKind.DEMO and demo in _DEMO_VARIANTS else rule
        charge(limits, chosen, principal.owner, cost)

    return Depends(check)
