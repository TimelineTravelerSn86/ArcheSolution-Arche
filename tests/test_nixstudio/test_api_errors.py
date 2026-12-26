import pytest

from nixstudio.api.errors import http_error_for
from nixstudio.runner import (
    RunnerBusyError,
    RunnerDisabledError,
    RunnerError,
    RunnerUnavailableError,
    RunRejectedError,
)


@pytest.mark.parametrize(
    "error,status",
    [
        (RunRejectedError("the cell is empty"), 422),
        (RunnerDisabledError("bash cells are disabled"), 403),
        (RunnerBusyError("too many cells"), 429),
        (RunnerUnavailableError("nix is missing"), 503),
        (RunnerError("something else"), 500),
    ],
)
def test_each_runner_error_has_its_status_and_keeps_its_message(error, status):
    code, detail, _headers = http_error_for(error)
    assert code == status and detail == str(error)


def test_only_busy_answers_tell_the_client_when_to_retry():
    assert http_error_for(RunnerBusyError("x"))[2] == {"Retry-After": "1"}
    assert http_error_for(RunRejectedError("x"))[2] == {}
    assert http_error_for(RunnerUnavailableError("x"))[2] == {}


def test_subclasses_map_like_their_parents():
    class CustomBusy(RunnerBusyError):
        pass

    assert http_error_for(CustomBusy("x"))[0] == 429


# -- notebooks and the database -----------------------------------------------------------
from arche.ext.database import DatabaseBusyError, DatabaseError, MigrationError  # noqa: E402
from nixstudio.api.errors import HANDLED  # noqa: E402
from nixstudio.auth import AuthError  # noqa: E402
from nixstudio.catalog import CatalogError  # noqa: E402
from nixstudio.closure import ClosureError  # noqa: E402
from nixstudio.diff import DiffError  # noqa: E402
from nixstudio.nix import NixError  # noqa: E402
from nixstudio.notebooks import (  # noqa: E402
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
from nixstudio.scope import ScopeError  # noqa: E402
from nixstudio.terminal import TerminalError  # noqa: E402


@pytest.mark.parametrize(
    "error,status",
    [
        (NotebookNotFoundError("no notebook"), 404),
        (CellNotFoundError("no cell"), 404),
        (RevisionConflictError(1, 2), 409),
        (LimitExceededError("too big"), 413),
        (InvalidNotebookError("empty title"), 422),
        (ImportFormatError("not valid JSON"), 422),
        (UnknownFormatError("no such format"), 422),
        (NotebooksUnavailableError("no runner"), 503),
        (DatabaseBusyError("pool full"), 503),
        (DatabaseError("locked"), 503),
        (MigrationError("edited"), 503),
        (NotebooksError("unexpected"), 500),
    ],
)
def test_each_notebook_error_has_its_status(error, status):
    assert http_error_for(error)[0] == status


def test_a_conflict_says_which_revision_is_current():
    code, detail, headers = http_error_for(RevisionConflictError(1, 7))
    assert code == 409 and headers == {"X-Current-Revision": "7"} and "revision 7" in detail


def test_database_internals_are_not_shown_to_clients_but_a_busy_pool_may_be_retried():
    _, detail, headers = http_error_for(DatabaseError("sqlite3.OperationalError: /home/me/x.db"))
    assert detail == "the database is not available right now" and headers == {}
    code, detail, headers = http_error_for(DatabaseBusyError("the task pool is full"))
    assert (code, headers) == (503, {"Retry-After": "1"}) and "pool is full" in detail


def test_unexpected_errors_of_the_notebooks_family_are_500_with_their_own_message():
    assert http_error_for(NotebooksError("odd")) == (500, "odd", {})


def test_the_app_handles_exactly_these_families_of_error():
    assert set(HANDLED) == {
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
    }


def test_every_error_the_notebooks_module_can_raise_is_mapped_to_a_deliberate_status():
    import nixstudio.notebooks.errors as errors

    classes = [
        c
        for c in vars(errors).values()
        if isinstance(c, type) and issubclass(c, NotebooksError) and c is not NotebooksError
    ]
    assert classes and all(
        http_error_for(c("x") if c is not RevisionConflictError else c(1, 2))[0] != 500
        for c in classes
    )


# -- nix, closures and diffs --------------------------------------------------------------
from nixstudio.closure import (  # noqa: E402
    ClosureNotFoundError,
    ClosureTooLargeError,
    ClosureUnavailableError,
    InvalidClosureDataError,
    NodeNotFoundError,
    SourceNotAllowedError,
)
from nixstudio.diff import (  # noqa: E402
    DerivationNotFoundError,
    DiffSourceNotAllowedError,
    DiffTooLargeError,
    DiffUnavailableError,
    InvalidDerivationDataError,
)
from nixstudio.nix import (  # noqa: E402
    NixCommandError,
    NixOutputTooLargeError,
    NixTargetNotAllowedError,
    NixTimeoutError,
    NixUnavailableError,
)


@pytest.mark.parametrize(
    "error,status",
    [
        (NixTargetNotAllowedError("no"), 403),
        (NixUnavailableError("no nix"), 503),
        (NixCommandError("error: path is not valid"), 422),
        (NixTimeoutError("slow"), 504),
        (NixOutputTooLargeError("big"), 413),
        (SourceNotAllowedError("samples off"), 403),
        (InvalidClosureDataError("not json"), 422),
        (ClosureTooLargeError("big"), 413),
        (ClosureNotFoundError("expired"), 404),
        (NodeNotFoundError("no package"), 404),
        (ClosureUnavailableError("no nix"), 503),
        (DiffSourceNotAllowedError("samples off"), 403),
        (InvalidDerivationDataError("not json"), 422),
        (DerivationNotFoundError("choose one"), 422),
        (DiffTooLargeError("big"), 413),
        (DiffUnavailableError("no nix"), 503),
    ],
)
def test_each_nix_closure_and_diff_error_has_its_status(error, status):
    assert http_error_for(error)[0] == status


def test_nixs_own_message_reaches_the_client():
    assert http_error_for(NixCommandError("error: path '/nix/store/x' is not valid")) == (
        422,
        "error: path '/nix/store/x' is not valid",
        {},
    )


def test_every_error_these_modules_can_raise_is_mapped_to_a_deliberate_status():
    import nixstudio.closure.errors as closure_errors
    import nixstudio.diff.errors as diff_errors
    import nixstudio.nix.errors as nix_errors

    for module, base in (
        (closure_errors, ClosureError),
        (diff_errors, DiffError),
        (nix_errors, NixError),
    ):
        classes = [
            c
            for c in vars(module).values()
            if isinstance(c, type) and issubclass(c, base) and c is not base
        ]
        assert classes
        for kind in classes:
            assert http_error_for(kind("x"))[0] != 500, kind.__name__


# -- the catalog and the terminal ---------------------------------------------------------
from nixstudio.catalog import (  # noqa: E402
    CatalogUnavailableError,
    EntryNotFoundError,
    InvalidCatalogRequestError,
    InvalidEntryError,
)
from nixstudio.terminal import (  # noqa: E402
    InvalidCommandLineError,
    InvalidSessionRequestError,
    SessionBusyError,
    SessionLimitError,
    SessionNotFoundError,
)


@pytest.mark.parametrize(
    "error,status",
    [
        (EntryNotFoundError("no catalog entry 'x'"), 404),
        (InvalidCatalogRequestError("level must be one of"), 422),
        (CatalogUnavailableError("no notebooks module"), 503),
        (SessionNotFoundError("no terminal session 'x'"), 404),
        (SessionLimitError("you already have 8 terminal sessions open"), 429),
        (SessionBusyError("a command is still running"), 409),
        (InvalidCommandLineError("the line is too long"), 422),
        (InvalidSessionRequestError("the host name must be text"), 422),
        (CatalogError("something else"), 500),
        (TerminalError("something else"), 500),
    ],
)
def test_each_catalog_and_terminal_error_has_its_status_and_keeps_its_message(error, status):
    code, detail, _headers = http_error_for(error)
    assert code == status and detail == str(error)


def test_a_malformed_catalog_entry_is_a_server_problem_not_the_clients():
    # it is raised while the catalog loads, never by a request, so no client status fits it
    assert http_error_for(InvalidEntryError("entry 'x' has no cells"))[0] == 500


def test_every_error_a_request_can_make_these_modules_raise_is_mapped_deliberately():
    import nixstudio.catalog.errors as catalog_errors
    import nixstudio.terminal.errors as terminal_errors

    for module, base, build_time in (
        (catalog_errors, CatalogError, {InvalidEntryError}),
        (terminal_errors, TerminalError, set()),
    ):
        classes = [
            c
            for c in vars(module).values()
            if isinstance(c, type) and issubclass(c, base) and c is not base and c not in build_time
        ]
        assert classes
        for kind in classes:
            assert http_error_for(kind("x"))[0] != 500, kind.__name__


# -- sign-in and API tokens ---------------------------------------------------------------
import nixstudio.auth.errors as auth_errors  # noqa: E402
from nixstudio.auth import (  # noqa: E402
    AuthTokenNotFoundError,
    InsufficientScopeError,
    InvalidTokenRequestError,
    NotAuthenticatedError,
    TokenLimitError,
    TokenNotAllowedError,
)


@pytest.mark.parametrize(
    "error,status",
    [
        (NotAuthenticatedError("sign in to continue"), 401),
        (InsufficientScopeError("run"), 403),
        (TokenNotAllowedError("only a browser may do this"), 403),
        (InvalidTokenRequestError("unknown scope 'admin'"), 422),
        (TokenLimitError("already has 20 API tokens"), 409),
        (AuthTokenNotFoundError("no API token 'x'"), 404),
    ],
)
def test_each_sign_in_and_token_error_has_its_status_and_keeps_its_message(error, status):
    code, detail, _headers = http_error_for(error)
    assert (code, detail) == (status, str(error))


def test_a_client_is_told_how_to_authenticate_and_which_scope_it_lacks():
    _, _, headers = http_error_for(NotAuthenticatedError("sign in"))
    assert headers == {"WWW-Authenticate": "Bearer"}
    _, detail, headers = http_error_for(InsufficientScopeError("write"))
    assert headers == {"WWW-Authenticate": 'Bearer error="insufficient_scope", scope="write"'}
    assert "'write'" in detail
    assert http_error_for(TokenNotAllowedError("x"))[2] == {}


def test_every_error_the_auth_module_can_raise_is_mapped_to_a_deliberate_status():
    classes = [
        c
        for c in vars(auth_errors).values()
        if isinstance(c, type) and issubclass(c, AuthError) and c is not AuthError
    ]
    assert len(classes) >= 15
    for kind in classes:
        try:
            error = kind("x")
        except TypeError:
            error = kind("invalid", "x")  # LoginError takes a code and a message
        assert http_error_for(error)[0] != 500, kind.__name__
