"""Exceptions of the notebooks module. The API layer maps each one to an HTTP status."""

from __future__ import annotations


class NotebooksError(Exception):
    """Base class of every error raised by ``nixstudio.notebooks`` itself."""


class NotebookNotFoundError(NotebooksError):
    """No such notebook (or it belongs to someone else: the two are indistinguishable)."""


class CellNotFoundError(NotebooksError):
    """The notebook exists but has no cell with that id."""


class InvalidNotebookError(NotebooksError):
    """The input is unacceptable: an empty title, a bad cell kind, a malformed query..."""


class LimitExceededError(NotebooksError):
    """A configured limit (cells, bytes, notebooks per owner...) would be exceeded."""


class RevisionConflictError(NotebooksError):
    """The notebook changed since the client last read it."""

    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(
            f"the notebook is at revision {actual}, not {expected}: someone else changed it"
        )
        self.expected = expected
        self.actual = actual


class UnknownFormatError(NotebooksError):
    """No import/export format has that name (or none recognises the file)."""


class ImportFormatError(NotebooksError):
    """The file is not a valid notebook of the format it claims to be."""


class NotebooksUnavailableError(NotebooksError):
    """A needed module is not connected (the database, or the runner for running cells)."""
