"""nixstudio.nix: asking the ``nix`` command line, and understanding store paths."""

from nixstudio.nix._meta import NAME, VERSION
from nixstudio.nix.api import NixApi
from nixstudio.nix.errors import (
    NixCommandError,
    NixError,
    NixOutputTooLargeError,
    NixTargetNotAllowedError,
    NixTimeoutError,
    NixUnavailableError,
)
from nixstudio.nix.offload import offload
from nixstudio.nix.properties import NixConfig
from nixstudio.nix.protocols import NixProtocol, NixSettings
from nixstudio.nix.service import NixCli
from nixstudio.nix.storepath import (
    BASE_NAME,
    STORE_DIR,
    StorePath,
    compare_versions,
    human_size,
    inside_store,
    parse_name,
    parse_store_path,
)

__version__ = VERSION

__all__ = [
    "BASE_NAME",
    "NAME",
    "STORE_DIR",
    "NixApi",
    "NixCli",
    "NixCommandError",
    "NixConfig",
    "NixError",
    "NixOutputTooLargeError",
    "NixProtocol",
    "NixSettings",
    "NixTargetNotAllowedError",
    "NixTimeoutError",
    "NixUnavailableError",
    "StorePath",
    "compare_versions",
    "human_size",
    "inside_store",
    "offload",
    "parse_name",
    "parse_store_path",
]
