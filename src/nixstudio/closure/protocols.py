"""Every contract of the closure module."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from nixstudio.closure.graph import Analysis
from nixstudio.closure.models import (
    Closure,
    ClosureStatus,
    NodeDetail,
    SourceSpec,
    Weights,
)


@runtime_checkable
class ClosureSettings(Protocol):
    """The settings this module reserves (missing keys fall back to ``ClosureConfig``)."""

    @property
    def closure_max_paths(self) -> int: ...

    @property
    def closure_max_input_bytes(self) -> int: ...

    @property
    def closure_samples(self) -> bool: ...

    @property
    def closure_cache_size(self) -> int: ...

    @property
    def closure_cache_ttl(self) -> float: ...

    @property
    def closure_layout_sweeps(self) -> int: ...

    @property
    def closure_mermaid_limit(self) -> int: ...

    @property
    def closure_weights_top(self) -> int: ...


@runtime_checkable
class ClosureProtocol(Protocol):
    """Reading, analysing and drawing the dependency closure of store paths."""

    async def load(self, source: SourceSpec) -> Closure:
        """Read a closure (pasted JSON, a path asked of nix, or a sample) without analysing it."""
        ...

    async def analyze(self, source: SourceSpec, *, root: str | None = None) -> Analysis:
        """Read and analyse, and keep the result for ``analysis(id)``. ``root`` narrows it to what
        one package needs. Analysing the same content again is answered from the cache."""
        ...

    async def analysis(self, analysis_id: str) -> Analysis:
        """A kept analysis. Raises ``ClosureNotFoundError`` if it expired: analyse again."""
        ...

    async def inspect(self, analysis_id: str, node: str) -> NodeDetail: ...

    async def mermaid(
        self,
        analysis_id: str,
        *,
        direction: str = "TD",
        limit: int | None = None,
        reduce: bool = True,
        highlight: str | None = None,
    ) -> str: ...

    async def weights(
        self, analysis_id: str, *, top: int | None = None, by: str = "package"
    ) -> Weights: ...

    def status(self) -> ClosureStatus: ...
