"""Fair use: how often one person may ask for something expensive.

A rule is charged to the signed-in owner (see ``deps``), so one person cannot use up the
runner for everybody else. Refusals are ordinary ``429`` answers with ``Retry-After``. The
numbers are defaults; an operator changes them with ``limits_overrides`` (``run=60/60``).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, HTTPException

from arche.hosts.fastapi import Provide
from arche.limits import LimitsProtocol, RateLimitedError, Rule
from nixstudio.api.deps import Owner
from nixstudio.api.errors import http_error_for

RULES = (
    Rule("run", capacity=30, per_second=0.5),  # a cell is evaluated by Nix
    Rule("terminal", capacity=60, per_second=2.0),  # one command line in the shell
)


def rate_limited(rule: str, cost: float = 1.0) -> Any:
    """A route dependency: charge ``cost`` to the caller's allowance for ``rule``, or 429."""

    async def check(
        owner: Owner, limits: Annotated[LimitsProtocol, Provide(LimitsProtocol)]
    ) -> None:
        try:
            limits.enforce(rule, owner, cost)
        except RateLimitedError as error:
            status, detail, headers = http_error_for(error)
            raise HTTPException(status_code=status, detail=detail, headers=headers) from error

    return Depends(check)
