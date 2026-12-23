"""Exceptions of the auth module. The API layer maps each one to an HTTP status."""

from __future__ import annotations


class AuthError(Exception):
    """Base class of every error raised by ``nixstudio.auth`` itself."""


class NotAuthenticatedError(AuthError):
    """There is no valid session: sign in first (or the session expired or was revoked)."""


class OriginNotAllowedError(AuthError):
    """A browser request that changes something came from a site that is not allowed to."""


class UnknownProviderError(AuthError):
    """Nothing is configured for that way of signing in."""


class LoginError(AuthError):
    """A sign-in attempt failed. ``code`` is a short, stable reason a front end can show:
    ``denied`` (the person refused or cancelled), ``invalid`` (expired, reused or started in
    another browser) or ``provider`` (Google or GitHub could not confirm who they are)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class ProviderError(AuthError):
    """The identity provider refused a request or could not be reached."""


class DemoDisabledError(AuthError):
    """Demo accounts are switched off."""


class AuthBusyError(AuthError):
    """Too many sign-ins are in progress right now; try again in a moment."""


class DemoLimitError(AuthBusyError):
    """The server already holds as many demo accounts as it is willing to."""


class AuthSessionNotFoundError(AuthError):
    """The account has no signed-in session with that id."""


class DemoPasswordError(AuthError):
    """This server asks for a password to start a demo account, and it was missing or wrong."""


class InsufficientScopeError(AuthError):
    """The API token is valid but was not given the scope this request needs."""

    def __init__(self, scope: str) -> None:
        super().__init__(f"this API token does not have the {scope!r} scope")
        self.scope = scope


class TokenNotAllowedError(AuthError):
    """Only a signed-in browser session may do this (an API token may not, and a demo or local
    account has no tokens)."""


class InvalidTokenRequestError(AuthError):
    """A token cannot be created as asked: no name, an unknown scope, a lifetime out of range."""


class TokenLimitError(AuthError):
    """The account already has as many API tokens as it may have; revoke one first."""


class AuthTokenNotFoundError(AuthError):
    """The account has no API token with that id."""


class AuthUnavailableError(AuthError):
    """The work cannot be done now: no database, no HTTP client, or data that could not be
    removed."""
