"""nixstudio.diff: why two builds differ.

Compares two derivations (and, recursively, why their inputs changed: a new version, a changed
source or build flag, an added or removed input) and two closures (what a change added, removed,
upgraded or rebuilt, and what it did to the size).
"""

from nixstudio.diff._meta import NAME, VERSION
from nixstudio.diff.api import DiffApi
from nixstudio.diff.engine import (
    DiffOptions,
    diff_closures,
    diff_derivations,
    parse_flag_keys,
    pick_root,
)
from nixstudio.diff.errors import (
    DerivationNotFoundError,
    DiffError,
    DiffSourceNotAllowedError,
    DiffTooLargeError,
    DiffUnavailableError,
    InvalidDerivationDataError,
)
from nixstudio.diff.models import (
    ClosureDiff,
    Derivation,
    DerivationDiff,
    DerivationDiffResult,
    DerivationSet,
    DiffStatus,
    DiffSummary,
    DrvRef,
    EnvChange,
    FlagChange,
    InputChange,
    PackageChange,
    SourceChange,
    VersionChange,
)
from nixstudio.diff.properties import DEFAULT_FLAG_KEYS, DiffConfig
from nixstudio.diff.protocols import DiffProtocol, DiffSettings
from nixstudio.diff.samples import derivation_json, sample_names
from nixstudio.diff.serialization import parse_derivations
from nixstudio.diff.service import DiffService
from nixstudio.diff.textdiff import Hunk, Op, ValueDiff, diff_value, normalize_hashes

__version__ = VERSION

__all__ = [
    "DEFAULT_FLAG_KEYS",
    "NAME",
    "ClosureDiff",
    "Derivation",
    "DerivationDiff",
    "DerivationDiffResult",
    "DerivationNotFoundError",
    "DerivationSet",
    "DiffApi",
    "DiffConfig",
    "DiffError",
    "DiffOptions",
    "DiffProtocol",
    "DiffService",
    "DiffSettings",
    "DiffSourceNotAllowedError",
    "DiffStatus",
    "DiffSummary",
    "DiffTooLargeError",
    "DiffUnavailableError",
    "DrvRef",
    "EnvChange",
    "FlagChange",
    "Hunk",
    "InputChange",
    "InvalidDerivationDataError",
    "Op",
    "PackageChange",
    "SourceChange",
    "ValueDiff",
    "VersionChange",
    "derivation_json",
    "diff_closures",
    "diff_derivations",
    "diff_value",
    "normalize_hashes",
    "parse_derivations",
    "parse_flag_keys",
    "pick_root",
    "sample_names",
]
