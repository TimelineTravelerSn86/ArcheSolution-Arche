"""arche.settings: layered, typed, observable settings for every arche module.

This file is only the module's public surface; everything is implemented elsewhere.
The pydantic adapter is deliberately not imported here; import it from
``arche.settings.adapters.pydantic_model`` when you want it.
"""

from arche.core import LogTarget
from arche.settings._meta import NAME, VERSION
from arche.settings.accessor import make_accessor
from arche.settings.api import SettingsApi
from arche.settings.deferred import DeferredLogger
from arche.settings.errors import (
    SettingsConflictError,
    SettingsError,
    SettingsSourceError,
    SettingsStoreError,
    SettingValueError,
    UnknownSettingError,
)
from arche.settings.models import (
    LAYER_DEFAULT,
    LAYER_OVERRIDE,
    Candidate,
    Explanation,
    HistoryEntry,
    Section,
    SettingChange,
    SettingSpec,
    redact,
)
from arche.settings.properties import SettingsOptions
from arche.settings.protocols import (
    HistorySource,
    SettingsListener,
    SettingsProtocol,
    SettingsSource,
    SnapshotCodec,
    ValueCodec,
    WritableSource,
)
from arche.settings.sections import standard_sections
from arche.settings.serialization import JsonSnapshotCodec, JsonValueCodec, fingerprint
from arche.settings.service import Settings
from arche.settings.sources import (
    DotenvSource,
    EnvSource,
    FileSource,
    MemorySource,
    SqliteSettingsStore,
)

__version__ = VERSION

__all__ = [
    "LAYER_DEFAULT",
    "LAYER_OVERRIDE",
    "NAME",
    "Candidate",
    "DeferredLogger",
    "DotenvSource",
    "EnvSource",
    "Explanation",
    "FileSource",
    "HistoryEntry",
    "HistorySource",
    "JsonSnapshotCodec",
    "JsonValueCodec",
    "LogTarget",
    "MemorySource",
    "Section",
    "SettingChange",
    "SettingSpec",
    "SettingValueError",
    "Settings",
    "SettingsApi",
    "SettingsConflictError",
    "SettingsError",
    "SettingsListener",
    "SettingsOptions",
    "SettingsProtocol",
    "SettingsSource",
    "SettingsSourceError",
    "SettingsStoreError",
    "SnapshotCodec",
    "SqliteSettingsStore",
    "UnknownSettingError",
    "ValueCodec",
    "WritableSource",
    "fingerprint",
    "make_accessor",
    "redact",
    "standard_sections",
]
