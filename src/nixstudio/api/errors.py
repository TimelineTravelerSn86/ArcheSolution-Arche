"""How domain errors become HTTP answers (framework-free, so it is testable on its own)."""

from __future__ import annotations

from arche.ext.database import DatabaseBusyError, DatabaseError
from arche.limits import RateLimitedError
from nixstudio.auth import (
    AuthBusyError,
    AuthError,
    AuthSessionNotFoundError,
    AuthTokenNotFoundError,
    AuthUnavailableError,
    DemoDisabledError,
    DemoLimitError,
    DemoPasswordError,
    InsufficientScopeError,
    InvalidTokenRequestError,
    LoginError,
    NotAuthenticatedError,
    OriginNotAllowedError,
    ProviderError,
    TokenLimitError,
    TokenNotAllowedError,
    UnknownProviderError,
)
from nixstudio.catalog import (
    CatalogError,
    CatalogUnavailableError,
    EntryNotFoundError,
    InvalidCatalogRequestError,
)
from nixstudio.closure import (
    ClosureError,
    ClosureNotFoundError,
    ClosureTooLargeError,
    ClosureUnavailableError,
    InvalidClosureDataError,
    NodeNotFoundError,
    SourceNotAllowedError,
)
from nixstudio.diff import (
    DerivationNotFoundError,
    DiffError,
    DiffSourceNotAllowedError,
    DiffTooLargeError,
    DiffUnavailableError,
    InvalidDerivationDataError,
)
from nixstudio.nix import (
    NixCommandError,
    NixError,
    NixOutputTooLargeError,
    NixTargetNotAllowedError,
    NixTimeoutError,
    NixUnavailableError,
)
from nixstudio.notebooks import (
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
from nixstudio.runner import (
    RunnerBusyError,
    RunnerDisabledError,
    RunnerError,
    RunnerUnavailableError,
    RunRejectedError,
)
from nixstudio.scope import ScopeError
from nixstudio.terminal import (
    InvalidCommandLineError,
    InvalidSessionRequestError,
    SessionBusyError,
    SessionLimitError,
    SessionNotFoundError,
    TerminalError,
)

#: Every family of error the API turns into an answer (the app registers a handler for each).
HANDLED: tuple[type[Exception], ...] = (
    RunnerError,
    NotebooksError,
    DatabaseError,
    NixError,
    ClosureError,
    DiffError,
    CatalogError,
    TerminalError,
    AuthError,
    ScopeError,
)

# Most specific first: the first match wins.
_STATUS: tuple[tuple[type[Exception], int], ...] = (
    (RunRejectedError, 422),  # the request itself is unacceptable
    (ScopeError, 422),  # a nixpkgs lock line that does not lock
    (RunnerDisabledError, 403),  # switched off by configuration
    (RunnerBusyError, 429),  # too many cells in flight: retry shortly
    (RateLimitedError, 429),  # this person used up their allowance (see arche.limits)
    (RunnerUnavailableError, 503),  # cannot run here / shutting down
    (NotebookNotFoundError, 404),  # also: someone else's notebook
    (CellNotFoundError, 404),
    (RevisionConflictError, 409),  # edited elsewhere since the client read it
    (LimitExceededError, 413),  # a configured size or count limit
    (InvalidNotebookError, 422),
    (ImportFormatError, 422),
    (UnknownFormatError, 422),
    (NotebooksUnavailableError, 503),  # no runner / database connected
    (DatabaseBusyError, 503),  # the task pool had no room
    (DatabaseError, 503),
    (NixTargetNotAllowedError, 403),  # a path or installable that may not be asked about
    (NixUnavailableError, 503),  # no nix here
    (NixTimeoutError, 504),  # nix was too slow and was killed
    (NixOutputTooLargeError, 413),
    (NixCommandError, 422),  # nix said no: bad path, not valid, ...
    (SourceNotAllowedError, 403),
    (InvalidClosureDataError, 422),
    (ClosureTooLargeError, 413),
    (ClosureNotFoundError, 404),  # expired from the cache: analyse again
    (NodeNotFoundError, 404),
    (ClosureUnavailableError, 503),
    (DiffSourceNotAllowedError, 403),
    (InvalidDerivationDataError, 422),
    (DerivationNotFoundError, 422),  # none, or several and none chosen
    (DiffTooLargeError, 413),
    (DiffUnavailableError, 503),
    (EntryNotFoundError, 404),  # no such catalog entry
    (InvalidCatalogRequestError, 422),
    (CatalogUnavailableError, 503),  # injecting needs the notebooks module
    (SessionNotFoundError, 404),  # also: someone else's session, or one that expired
    (SessionLimitError, 429),  # too many open sessions
    (SessionBusyError, 409),  # a command is still running in that session
    (InvalidCommandLineError, 422),
    (InvalidSessionRequestError, 422),  # a host name that is not a plain name
    (NotAuthenticatedError, 401),  # no valid session: sign in
    (OriginNotAllowedError, 403),  # a browser request from a site that is not trusted
    (DemoDisabledError, 403),  # switched off by configuration
    (UnknownProviderError, 404),  # nothing configured for that provider
    (AuthSessionNotFoundError, 404),  # not one of the account's sessions
    (AuthTokenNotFoundError, 404),  # not one of the account's API tokens
    (InsufficientScopeError, 403),  # a valid token that was not given what this needs
    (TokenNotAllowedError, 403),  # only a browser session may do this
    (InvalidTokenRequestError, 422),  # no name, an unknown scope, a lifetime out of range
    (TokenLimitError, 409),  # as many tokens as the account may have: revoke one first
    (LoginError, 400),  # a sign-in that expired, was reused or was refused
    (ProviderError, 502),  # Google or GitHub failed or could not be reached
    (DemoLimitError, 503),  # too many demo accounts right now
    (DemoPasswordError, 403),  # this server asks for a password to start a demo account
    (AuthBusyError, 503),  # too many sign-ins in progress
    (AuthUnavailableError, 503),  # no database, or data that could not be erased
)
_RETRY = (RunnerBusyError, DatabaseBusyError)


def http_error_for(error: Exception) -> tuple[int, str, dict[str, str]]:
    """``(status code, detail, extra headers)`` for a domain error. Unknown ones are 500."""
    status = next((code for kind, code in _STATUS if isinstance(error, kind)), 500)
    detail = str(error)
    headers: dict[str, str] = {}
    if isinstance(error, _RETRY):
        headers["Retry-After"] = "1"
    if isinstance(error, RateLimitedError):
        headers.update(error.decision.headers())
    if isinstance(error, RevisionConflictError):
        headers["X-Current-Revision"] = str(error.actual)
    if isinstance(error, NotAuthenticatedError):
        headers["WWW-Authenticate"] = "Bearer"  # RFC 6750: how an API client is told to sign in
    if isinstance(error, InsufficientScopeError):
        headers["WWW-Authenticate"] = f'Bearer error="insufficient_scope", scope="{error.scope}"'
    if isinstance(error, DatabaseError) and not isinstance(error, DatabaseBusyError):
        detail = "the database is not available right now"  # internals stay in the log
    return status, detail, headers
