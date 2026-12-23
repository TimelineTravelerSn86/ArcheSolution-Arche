"""nixstudio.auth: who is asking.

Sign in with Google or GitHub, start a throw-away demo account, or (in open mode) use the
built-in local owner. A session is an opaque secret in an HttpOnly cookie; the database keeps
only its hash. This file is only the module's public surface; everything is implemented
elsewhere.
"""

from nixstudio.auth._meta import NAME, VERSION
from nixstudio.auth.api import AuthApi
from nixstudio.auth.cookies import CookieSpec
from nixstudio.auth.erasers import NotebooksEraser, TerminalEraser
from nixstudio.auth.errors import (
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
from nixstudio.auth.migrations import MIGRATIONS, MODULE
from nixstudio.auth.models import (
    BUILTIN_OWNER,
    SAFE_METHODS,
    SCOPE_READ,
    SCOPE_RUN,
    SCOPE_WRITE,
    SCOPES,
    AuthStats,
    AuthStatus,
    HttpReply,
    IssuedToken,
    LoginFlow,
    LoginResult,
    LoginStart,
    Principal,
    ProviderIdentity,
    ProviderInfo,
    PurgeReport,
    Removal,
    SessionRecord,
    TokenRecord,
    User,
    UserKind,
    scope_for_method,
)
from nixstudio.auth.network import Proxies, client_address, trusted_proxies
from nixstudio.auth.properties import AuthConfig
from nixstudio.auth.protocols import (
    AccountStore,
    AuthProtocol,
    AuthSettings,
    OAuthHttp,
    OAuthProvider,
    OwnerEraser,
    ProviderFactory,
)
from nixstudio.auth.providers import GitHubProvider, GoogleProvider, builtin_providers
from nixstudio.auth.redirects import (
    CALLBACK_PATH,
    LOGIN_PATH,
    callback_url,
    login_url,
    origin_of,
    safe_redirect,
)
from nixstudio.auth.service import BUILTIN_USER, AuthService
from nixstudio.auth.store import SqliteAccountStore
from nixstudio.auth.tokens import hash_token, new_id, new_token, pkce_challenge

__version__ = VERSION

__all__ = [
    "BUILTIN_OWNER",
    "BUILTIN_USER",
    "CALLBACK_PATH",
    "LOGIN_PATH",
    "MIGRATIONS",
    "MODULE",
    "NAME",
    "SAFE_METHODS",
    "SCOPES",
    "SCOPE_READ",
    "SCOPE_RUN",
    "SCOPE_WRITE",
    "AccountStore",
    "AuthApi",
    "AuthBusyError",
    "AuthConfig",
    "AuthError",
    "AuthProtocol",
    "AuthService",
    "AuthSessionNotFoundError",
    "AuthSettings",
    "AuthStats",
    "AuthStatus",
    "AuthTokenNotFoundError",
    "AuthUnavailableError",
    "CookieSpec",
    "DemoDisabledError",
    "DemoLimitError",
    "DemoPasswordError",
    "GitHubProvider",
    "GoogleProvider",
    "HttpReply",
    "InsufficientScopeError",
    "InvalidTokenRequestError",
    "IssuedToken",
    "LoginError",
    "LoginFlow",
    "LoginResult",
    "LoginStart",
    "NotAuthenticatedError",
    "NotebooksEraser",
    "OAuthHttp",
    "OAuthProvider",
    "OriginNotAllowedError",
    "OwnerEraser",
    "Principal",
    "ProviderError",
    "ProviderFactory",
    "ProviderIdentity",
    "ProviderInfo",
    "Proxies",
    "PurgeReport",
    "Removal",
    "SessionRecord",
    "SqliteAccountStore",
    "TerminalEraser",
    "TokenLimitError",
    "TokenNotAllowedError",
    "TokenRecord",
    "UnknownProviderError",
    "User",
    "UserKind",
    "builtin_providers",
    "callback_url",
    "client_address",
    "hash_token",
    "login_url",
    "new_id",
    "new_token",
    "origin_of",
    "pkce_challenge",
    "safe_redirect",
    "scope_for_method",
    "trusted_proxies",
]
