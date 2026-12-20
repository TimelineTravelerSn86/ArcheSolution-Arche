"""Every contract of the diff module."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from nixstudio.closure import SourceSpec
from nixstudio.diff.models import ClosureDiff, DerivationDiffResult, DiffStatus


@runtime_checkable
class DiffSettings(Protocol):
    """The settings this module reserves (missing keys fall back to ``DiffConfig``)."""

    @property
    def diff_max_input_bytes(self) -> int: ...

    @property
    def diff_max_derivations(self) -> int: ...

    @property
    def diff_max_depth(self) -> int: ...

    @property
    def diff_max_nodes(self) -> int: ...

    @property
    def diff_context_lines(self) -> int: ...

    @property
    def diff_max_value_chars(self) -> int: ...

    @property
    def diff_flag_keys(self) -> str: ...

    @property
    def diff_samples(self) -> bool: ...


@runtime_checkable
class DiffProtocol(Protocol):
    """Comparing two derivations, or two closures."""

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
        """Why are two derivations different builds? ``a`` and ``b`` are ``nix derivation
        show`` output (pasted), something to ask nix about, or ``sample:<name>``. With
        ``recursive`` the inputs that changed are explained too (their derivations must be in
        the data: ``--recursive``). ``root_a``/``root_b`` pick one derivation when a document
        holds several top-level ones."""
        ...

    async def closures(self, a: SourceSpec, b: SourceSpec) -> ClosureDiff:
        """What changed between two closures, by package, with size changes."""
        ...

    def status(self) -> DiffStatus: ...
