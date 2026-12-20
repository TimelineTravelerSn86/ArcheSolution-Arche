"""The closure service: where a closure comes from, analysis off the event loop, a cache."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from arche.core import DeferredLogger, LogTarget
from arche.pool.protocols import PoolProtocol
from nixstudio.closure.cache import AnalysisCache
from nixstudio.closure.errors import (
    ClosureNotFoundError,
    ClosureTooLargeError,
    ClosureUnavailableError,
    InvalidClosureDataError,
    SourceNotAllowedError,
)
from nixstudio.closure.graph import Analysis, analyze, resolve_package
from nixstudio.closure.mermaid import to_mermaid
from nixstudio.closure.models import (
    Closure,
    ClosureStatus,
    NodeDetail,
    SourceSpec,
    Weights,
)
from nixstudio.closure.properties import ClosureConfig
from nixstudio.closure.samples import SPECS, sample_json, sample_names
from nixstudio.closure.serialization import parse_path_info
from nixstudio.nix import NixProtocol, offload

_MERMAID_CEILING = 1000


class ClosureService:
    """Implements ``ClosureProtocol``."""

    def __init__(
        self,
        config: ClosureConfig,
        *,
        nix: NixProtocol | None = None,
        pool: PoolProtocol | None = None,
        logger: LogTarget | None = None,
        cache: AnalysisCache | None = None,
    ) -> None:
        self._config = config
        self._nix = nix
        self._pool = pool
        self._cache = cache or AnalysisCache(config)
        self._log = DeferredLogger()
        if logger is not None:
            self._log.attach(logger)

    # -- wiring -----------------------------------------------------------------------
    def attach_logger(self, logger: LogTarget) -> None:
        self._log.attach(logger)

    def use_nix(self, nix: NixProtocol | None) -> None:
        self._nix = nix

    def use_pool(self, pool: PoolProtocol | None) -> None:
        self._pool = pool

    # -- reading ----------------------------------------------------------------------
    async def load(self, source: SourceSpec) -> Closure:
        config = self._config
        if source.json is not None:
            if isinstance(source.json, str):
                size, limit = len(source.json.encode("utf-8")), config.max_input_bytes
                if size > limit:
                    raise ClosureTooLargeError(f"the data is {size} bytes; the limit is {limit}")
            data: Any = source.json
        elif source.path:
            data = await self._fetch(source.path)
        else:
            raise InvalidClosureDataError("give the closure as `json`, or a `path` to ask about")
        closure: Closure = await self._offload(parse_path_info, data, max_paths=config.max_paths)
        self._log.debug("closure read", paths=len(closure.packages), warnings=len(closure.warnings))
        return closure

    async def _fetch(self, target: str) -> str:
        """The ``nix path-info --recursive --json`` text for something the user named."""
        target = target.strip()
        if not target:
            raise InvalidClosureDataError("the path is empty")
        if target.startswith("sample:"):
            name = target[len("sample:") :]
            if not self._config.samples:
                raise SourceNotAllowedError("the built-in samples are switched off")
            if name not in SPECS:
                raise InvalidClosureDataError(
                    f"no sample {name!r}; the samples are: {', '.join(sample_names())}"
                )
            return sample_json(name)
        nix = self._nix
        if nix is None or not nix.available:
            raise ClosureUnavailableError(
                "nix is not installed here: paste the output of "
                "`nix path-info --recursive --json PATH` instead, or use a sample:<name>"
            )
        asked = nix.resolve_target(target)
        self._log.info("asking nix for a closure", target=asked)
        return await nix.run(["path-info", "--recursive", "--json", asked])

    # -- analysis ---------------------------------------------------------------------
    async def analyze(self, source: SourceSpec, *, root: str | None = None) -> Analysis:
        closure = await self.load(source)
        root_id = resolve_package(closure, root) if root else None
        key = closure.fingerprint if root_id is None else f"{closure.fingerprint}.{root_id[:8]}"
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        analysis: Analysis = await self._offload(
            analyze,
            closure,
            root=root_id,
            sweeps=self._config.layout_sweeps,
            analysis_id=key,
        )
        self._cache.put(key, analysis)
        return analysis

    async def analysis(self, analysis_id: str) -> Analysis:
        found = self._cache.get(analysis_id)
        if found is None:
            raise ClosureNotFoundError(
                f"no analysis {analysis_id!r}: it expired or never existed; "
                "analyse the closure again"
            )
        return found

    async def inspect(self, analysis_id: str, node: str) -> NodeDetail:
        return (await self.analysis(analysis_id)).detail(node)

    async def mermaid(
        self,
        analysis_id: str,
        *,
        direction: str = "TD",
        limit: int | None = None,
        reduce: bool = True,
        highlight: str | None = None,
    ) -> str:
        analysis = await self.analysis(analysis_id)
        wanted = self._config.mermaid_limit if limit is None else limit
        try:
            return to_mermaid(
                analysis,
                direction=direction,
                limit=min(max(wanted, 1), _MERMAID_CEILING),
                reduce=reduce,
                highlight=highlight,
            )
        except ValueError as exc:
            raise InvalidClosureDataError(str(exc)) from exc

    async def weights(
        self, analysis_id: str, *, top: int | None = None, by: str = "package"
    ) -> Weights:
        if by not in ("package", "pname"):
            raise InvalidClosureDataError("`by` must be package or pname")
        analysis = await self.analysis(analysis_id)
        return analysis.weights(self._config.weights_top if top is None else max(top, 1), by=by)

    def status(self) -> ClosureStatus:
        config = self._config
        return ClosureStatus(
            nix_available=self._nix is not None and self._nix.available,
            installables_allowed=self._nix is not None and self._nix.allows_installables,
            samples=sample_names() if config.samples else (),
            cached=len(self._cache),
        )

    async def _offload(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        return await offload(
            self._pool,
            "closure",
            fn,
            *args,
            on_busy=lambda: ClosureUnavailableError("the task pool is full; try again shortly"),
            **kwargs,
        )
