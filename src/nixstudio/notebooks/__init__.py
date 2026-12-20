"""nixstudio.notebooks: notebooks of markdown, Nix and bash cells, stored and searchable.

This file is only the module's public surface; everything is implemented elsewhere.
"""

from nixstudio.notebooks._meta import NAME, VERSION
from nixstudio.notebooks.api import NotebooksApi
from nixstudio.notebooks.errors import (
    CellNotFoundError,
    ImportFormatError,
    InvalidNotebookError,
    LimitExceededError,
    NotebookNotFoundError,
    NotebooksError,
    NotebooksUnavailableError,
    RevisionConflictError,
    UnknownFormatError,
)
from nixstudio.notebooks.events import (
    CellFinished,
    CellOutput,
    CellSkipped,
    CellStarted,
    NotebookEvent,
    RunDone,
)
from nixstudio.notebooks.formats import IpynbFormat, NativeFormat, NixFileFormat, builtin_formats
from nixstudio.notebooks.migrations import MIGRATIONS, MODULE
from nixstudio.notebooks.models import (
    LIST_ORDERS,
    Cell,
    CellDraft,
    CellPatch,
    CellRun,
    CellType,
    Change,
    ExportedFile,
    FormatInfo,
    Insertion,
    LastRun,
    Notebook,
    NotebookDraft,
    NotebookHeader,
    NotebooksStats,
    NotebookSummary,
    Output,
    Page,
    SearchHit,
    TagCount,
)
from nixstudio.notebooks.properties import NotebooksConfig
from nixstudio.notebooks.protocols import (
    NotebookFormat,
    NotebooksProtocol,
    NotebooksSettings,
    NotebookStore,
    RowCodec,
)
from nixstudio.notebooks.serialization import JsonRowCodec
from nixstudio.notebooks.service import NotebookService
from nixstudio.notebooks.store import SqliteNotebookStore

__version__ = VERSION

__all__ = [
    "LIST_ORDERS",
    "MIGRATIONS",
    "MODULE",
    "NAME",
    "Cell",
    "CellDraft",
    "CellFinished",
    "CellNotFoundError",
    "CellOutput",
    "CellPatch",
    "CellRun",
    "CellSkipped",
    "CellStarted",
    "CellType",
    "Change",
    "ExportedFile",
    "FormatInfo",
    "ImportFormatError",
    "Insertion",
    "InvalidNotebookError",
    "IpynbFormat",
    "JsonRowCodec",
    "LastRun",
    "LimitExceededError",
    "NativeFormat",
    "NixFileFormat",
    "Notebook",
    "NotebookDraft",
    "NotebookEvent",
    "NotebookFormat",
    "NotebookHeader",
    "NotebookNotFoundError",
    "NotebookService",
    "NotebookStore",
    "NotebookSummary",
    "NotebooksApi",
    "NotebooksConfig",
    "NotebooksError",
    "NotebooksProtocol",
    "NotebooksSettings",
    "NotebooksStats",
    "NotebooksUnavailableError",
    "Output",
    "Page",
    "RevisionConflictError",
    "RowCodec",
    "RunDone",
    "SearchHit",
    "SqliteNotebookStore",
    "TagCount",
    "UnknownFormatError",
    "builtin_formats",
]
