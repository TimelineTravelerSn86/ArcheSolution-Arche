"""The diff service: where derivations come from, comparison off the event loop."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from arche.core import DeferredLogger, LogTarget
from arche.pool.protocols import PoolProtocol
from nixstudio.closure import ClosureProtocol, SourceSpec
from nixstudio.diff.engine import DiffOptions, diff_closures, diff_derivations, parse_flag_keys
from nixstudio.diff.errors import (
    DiffSourceNotAllowedError,
    DiffTooLargeError,
    DiffUnavailableError,
    InvalidDerivationDataError,
)
from nixstudio.diff.models import ClosureDiff, DerivationDiffResult, DerivationSet, DiffStatus
from nixstudio.diff.properties import DiffConfig
from nixstudio.diff.samples import DESCRIPTIONS, derivation_json, sample_names
from nixstudio.diff.serialization import parse_derivations
from nixstudio.nix import NixProtocol, offload


async def _both[T, U](first: Awaitable[T], second: Awaitable[U]) -> tuple[T, U]:
    """Run two loads at once. If both fail, the first one's error is the one reported, however
    the race between them went."""
    one, two = await asyncio.gather(first, second, return_exceptions=True)
    if isinstance(one, BaseException):
        raise one
    if isinstance(two, BaseException):
        raise two
    return one, two


class DiffService:
    """Implements ``DiffProtocol``."""

    def __init__(
        self,
        config: DiffConfig,
        *,
        closure: ClosureProtocol | None = None,
        nix: NixProtocol | None = None,
        pool: PoolProtocol | None = None,
        logger: LogTarget | None = None,
    ) -> None:
        self._config = config
        self._closure = closure
        self._nix = nix
        self._pool = pool
        self._log = DeferredLogger()
        if logger is not None:
            self._log.attach(logger)

    # -- wiring -----------------------------------------------------------------------
    def attach_logger(self, logger: LogTarget) -> None:
        self._log.attach(logger)

    def use_closure(self, closure: ClosureProtocol | None) -> None:
        self._closure = closure

    def use_nix(self, nix: NixProtocol | None) -> None:
        self._nix = nix

    def use_pool(self, pool: PoolProtocol | None) -> None:
        self._pool = pool

    # -- the two comparisons ----------------------------------------------------------
    async def derivations(
        self,
        a: SourceSpec,
        b: SourceSpec,
        *,
        root_a: str | None = None,
        root_b: str | None = None,
        recursive: bool = True,
        max_depth: int | None = None,
    ) -> DerivationDiffResult:
        left, right = await _both(self._load(a, recursive), self._load(b, recursive))
        config = self._config
        options = DiffOptions(
            max_depth=config.max_depth if max_depth is None else max(1, max_depth),
            max_nodes=config.max_nodes,
            context=config.context_lines,
            max_value_chars=config.max_value_chars,
            flag_keys=parse_flag_keys(config.flag_keys),
        )
        result: DerivationDiffResult = await self._offload(
            diff_derivations,
            left,
            right,
            root_a=root_a,
            root_b=root_b,
            recursive=recursive,
            options=options,
        )
        self._log.debug(
            "derivations compared",
            compared=result.summary.compared,
            upgraded=len(result.summary.upgraded),
        )
        return result

    async def closures(self, a: SourceSpec, b: SourceSpec) -> ClosureDiff:
        closure = self._closure
        if closure is None:
            raise DiffUnavailableError("comparing closures needs the closure module")
        left, right = await _both(closure.load(a), closure.load(b))
        diff: ClosureDiff = await self._offload(diff_closures, left, right)
        return diff

    def status(self) -> DiffStatus:
        return DiffStatus(
            nix_available=self._nix is not None and self._nix.available,
            samples=sample_names() if self._config.samples else (),
        )

    # -- reading ----------------------------------------------------------------------
    async def _load(self, source: SourceSpec, recursive: bool) -> DerivationSet:
        config = self._config
        if source.json is not None:
            if isinstance(source.json, str):
                size, limit = len(source.json.encode("utf-8")), config.max_input_bytes
                if size > limit:
                    raise DiffTooLargeError(f"the data is {size} bytes; the limit is {limit}")
            data: Any = source.json
        elif source.path:
            data = await self._fetch(source.path.strip(), recursive)
        else:
            raise InvalidDerivationDataError(
                "give the derivation as `json`, or a `path` to ask about"
            )
        parsed: DerivationSet = await self._offload(
            parse_derivations, data, max_derivations=config.max_derivations
        )
        return parsed

    async def _fetch(self, target: str, recursive: bool) -> str:
        if not target:
            raise InvalidDerivationDataError("the path is empty")
        if target.startswith("sample:"):
            name = target[len("sample:") :]
            if not self._config.samples:
                raise DiffSourceNotAllowedError("the built-in samples are switched off")
            if name not in DESCRIPTIONS:
                raise InvalidDerivationDataError(
                    f"no sample {name!r}; the samples are: {', '.join(sample_names())}"
                )
            return derivation_json(name)
        nix = self._nix
        if nix is None or not nix.available:
            raise DiffUnavailableError(
                "nix is not installed here: paste the output of `nix derivation show "
                "--recursive PATH` instead, or use a sample:<name>"
            )
        asked = nix.resolve_target(target)
        self._log.info("asking nix for a derivation", target=asked, recursive=recursive)
        argv = ["derivation", "show", *(["--recursive"] if recursive else []), asked]
        return await nix.run(argv)

    async def _offload(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        return await offload(
            self._pool,
            "diff",
            fn,
            *args,
            on_busy=lambda: DiffUnavailableError("the task pool is full; try again shortly"),
            **kwargs,
        )
