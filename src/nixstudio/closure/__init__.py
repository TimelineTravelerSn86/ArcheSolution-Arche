"""nixstudio.closure: the dependency closure of store paths, analysed and drawn.

Reads ``nix path-info --recursive --json`` (pasted, asked of nix, or a built-in sample) and
works out each package's own and total size, its place in dependency layers, why it is there,
where the bytes are, and a Mermaid diagram.
"""

from nixstudio.closure._meta import NAME, VERSION
from nixstudio.closure.api import ClosureApi
from nixstudio.closure.cache import AnalysisCache
from nixstudio.closure.errors import (
    ClosureError,
    ClosureNotFoundError,
    ClosureTooLargeError,
    ClosureUnavailableError,
    InvalidClosureDataError,
    NodeNotFoundError,
    SourceNotAllowedError,
)
from nixstudio.closure.graph import Analysis, analyze, resolve_package
from nixstudio.closure.mermaid import DIRECTIONS, to_mermaid
from nixstudio.closure.models import (
    Closure,
    ClosureStatus,
    NodeDetail,
    NodeInfo,
    Package,
    SourceSpec,
    WeightItem,
    Weights,
)
from nixstudio.closure.properties import ClosureConfig
from nixstudio.closure.protocols import ClosureProtocol, ClosureSettings
from nixstudio.closure.samples import sample_json, sample_names
from nixstudio.closure.serialization import parse_path_info
from nixstudio.closure.service import ClosureService

__version__ = VERSION

__all__ = [
    "DIRECTIONS",
    "NAME",
    "Analysis",
    "AnalysisCache",
    "Closure",
    "ClosureApi",
    "ClosureConfig",
    "ClosureError",
    "ClosureNotFoundError",
    "ClosureProtocol",
    "ClosureService",
    "ClosureSettings",
    "ClosureStatus",
    "ClosureTooLargeError",
    "ClosureUnavailableError",
    "InvalidClosureDataError",
    "NodeDetail",
    "NodeInfo",
    "NodeNotFoundError",
    "Package",
    "SourceNotAllowedError",
    "SourceSpec",
    "WeightItem",
    "Weights",
    "analyze",
    "parse_path_info",
    "resolve_package",
    "sample_json",
    "sample_names",
    "to_mermaid",
]
