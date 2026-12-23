"""Every contract of the auth module."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Protocol, runtime_checkable

from nixstudio.auth.cookies import CookieSpec
from nixstudio.auth.models import (
    AuthStats,
    AuthStatus,
    HttpReply,
    IssuedToken,
    LoginFlow,
    LoginResult,
    LoginStart,
    Principal,
    ProviderIdentity,
    PurgeReport,
    Removal,
    SessionRecord,
    TokenRecord,
    User,
    UserKind,
)
from nixstudio.auth.network import Proxies
from nixstudio.auth.properties import AuthConfig


@runtime_checkable
class AuthSettings(Protocol):
    """The settings this module reserves (missing keys fall back to ``AuthConfig``)."""

    @property
    def auth_mode(self) -> str: ...

    @property
    def auth_public_url(self) -> str: ...

    @property
    def auth_frontend_url(self) -> str: ...

    @property
    def auth_allowed_origins(self) -> str: ...

    @property
    def auth_cookie_name(self) -> str: ...

    @property
    def auth_cookie_secure(self) -> str: ...

    @property
    def auth_cookie_samesite(self) -> str: ...

    @property
    def auth_session_ttl(self) -> float: ...

    @property
    def auth_session_max_age(self) -> float: ...

    @property
    def auth_session_touch_interval(self) -> float: ...

    @property
    def auth_max_sessions(self) -> int: ...

    @property
    def auth_token_ttl(self) -> float: ...

    @property
    def auth_token_max_ttl(self) -> float: ...

    @property
    def auth_max_tokens(self) -> int: ...

    @property
    def auth_login_ttl(self) -> float: ...

    @property
    def auth_max_pending_logins(self) -> int: ...

    @property
    def auth_demo_enabled(self) -> bool: ...

    @property
    def auth_demo_password(self) -> str: ...

    @property
    def auth_trusted_proxies(self) -> Proxies: ...

    @property
    def auth_demo_ttl(self) -> float: ...

    @property
    def auth_demo_max_accounts(self) -> int: ...

    @property
    def auth_purge_interval(self) -> float: ...

    @property
    def auth_http_timeout(self) -> float: ...

    @property
    def auth_google_client_id(self) -> str: ...

    @property
    def auth_google_client_secret(self) -> str: ...

    @property
    def auth_github_client_id(self) -> str: ...

    @property
    def auth_github_client_secret(self) -> str: ...


@runtime_checkable
class OAuthHttp(Protocol):
    """The two HTTP calls finishing an OAuth sign-in needs. Swap it to use another client or a
    fake in tests. Network failures raise ``ProviderError``."""

    async def post_form(
        self, url: str, data: Mapping[str, str], headers: Mapping[str, str] | None = None
    ) -> HttpReply: ...

    async def get(self, url: str, headers: Mapping[str, str] | None = None) -> HttpReply: ...


@runtime_checkable
class OAuthProvider(Protocol):
    """One way of signing in: Google, GitHub... (OAuth 2 authorization code flow with PKCE)."""

    @property
    def name(self) -> str:
        """The short id used in URLs (``google``)."""
        ...

    @property
    def label(self) -> str:
        """What a button says (``Google``)."""
        ...

    def authorize_url(self, *, redirect_uri: str, state: str, challenge: str) -> str:
        """Where to send the browser so the person can approve."""
        ...

    async def identity(
        self, http: OAuthHttp, *, code: str, verifier: str, redirect_uri: str
    ) -> ProviderIdentity:
        """Trade the code for who the person is. Raises ``ProviderError`` if the provider
        refuses or answers nonsense."""
        ...


#: Builds a provider from the current settings, or None when it is not configured. It is
#: called on every use, so changing a client id in the settings takes effect at once.
ProviderFactory = Callable[[AuthConfig], OAuthProvider | None]


@runtime_checkable
class OwnerEraser(Protocol):
    """Something that keeps data per owner and can erase all of one owner's data. Deleting an
    account (or an expired demo account) calls every eraser, so nothing is left behind."""

    @property
    def name(self) -> str: ...

    async def erase_owner(self, owner: str) -> int:
        """Delete everything kept for ``owner``; returns how many things went."""
        ...


@runtime_checkable
class AccountStore(Protocol):
    """Where accounts, sessions and started sign-ins live. Every method is synchronous and
    atomic on its own; the service combines several in one transaction where an operation
    needs more than one."""

    def find_user(self, user_id: str) -> User | None: ...

    def find_identity(self, provider: str, subject: str) -> User | None: ...

    def create_user(self, user: User) -> None: ...

    def update_user(self, user: User) -> None: ...

    def delete_user(self, user_id: str) -> bool:
        """Delete the account, its sessions and its API tokens."""
        ...

    def count_users(self, kind: UserKind | None = None) -> int: ...

    def expired_users(self, now: float, limit: int) -> tuple[str, ...]:
        """Ids of accounts whose end of life has passed (demo accounts only)."""
        ...

    def add_session(self, record: SessionRecord, token_hash: str) -> None: ...

    def lookup(self, token_hash: str) -> tuple[SessionRecord, User] | None: ...

    def touch_session(self, session_id: str, last_seen_at: float, expires_at: float) -> None: ...

    def sessions_of(self, user_id: str) -> tuple[SessionRecord, ...]:
        """Newest first."""
        ...

    def delete_session(self, user_id: str, session_id: str) -> bool: ...

    def trim_sessions(self, user_id: str, keep: int) -> int:
        """Delete all but the ``keep`` newest sessions of one account."""
        ...

    def delete_expired_sessions(self, now: float) -> int: ...

    def add_token(self, record: TokenRecord, token_hash: str) -> None: ...

    def lookup_token(self, token_hash: str) -> tuple[TokenRecord, User] | None: ...

    def touch_token(self, token_id: str, last_used_at: float) -> None: ...

    def tokens_of(self, user_id: str) -> tuple[TokenRecord, ...]:
        """Newest first."""
        ...

    def count_tokens(self, user_id: str) -> int: ...

    def delete_token(self, user_id: str, token_id: str) -> bool: ...

    def delete_expired_tokens(self, now: float) -> int: ...

    def add_flow(self, flow: LoginFlow) -> None: ...

    def take_flow(self, state_hash: str) -> LoginFlow | None:
        """Remove and return a started sign-in: it can be finished once, by exactly one
        caller, however many ask at the same moment."""
        ...

    def count_flows(self) -> int: ...

    def delete_expired_flows(self, now: float) -> int: ...

    def stats(self) -> AuthStats: ...


@runtime_checkable
class AuthProtocol(Protocol):
    """What the API and other modules depend on: who is asking, and how people sign in."""

    @property
    def mode(self) -> str: ...

    @property
    def cookie_name(self) -> str: ...

    @property
    def binding_cookie_name(self) -> str: ...

    def status(self) -> AuthStatus: ...

    def origins(self) -> tuple[str, ...]:
        """The sites whose browser requests are trusted (for CORS and ``check_origin``)."""
        ...

    def check_origin(self, method: str, origin: str | None) -> None:
        """Refuse a browser request that changes something (not GET/HEAD/OPTIONS) from a site
        that is not trusted. A request with no ``Origin`` header (curl, a server) passes."""
        ...

    def safe_redirect(self, target: str | None) -> str | None: ...

    def failure_redirect(self, code: str) -> str:
        """The front-end address to send the browser to when a sign-in failed."""
        ...

    def session_cookie(self, token: str, max_age: int) -> CookieSpec: ...

    def clear_session_cookie(self) -> CookieSpec: ...

    def binding_cookie(self, value: str) -> CookieSpec: ...

    def clear_binding_cookie(self) -> CookieSpec: ...

    async def begin_login(self, provider: str, redirect: str | None = None) -> LoginStart: ...

    async def complete_login(
        self,
        provider: str,
        *,
        code: str,
        state: str,
        binding: str,
        agent: str = "",
        error: str | None = None,
    ) -> LoginResult: ...

    def client_address(self, peer: str | None, forwarded_for: str | None) -> str:
        """The key that stands for the client of a request (see ``auth.network``): the
        forwarded address only when ``peer`` is one of the configured proxies."""
        ...

    async def demo_login(self, *, agent: str = "", password: str | None = None) -> LoginResult: ...

    async def authenticate(self, token: str | None) -> Principal | None:
        """The session a cookie value belongs to, or None. Never raises for a bad token."""
        ...

    async def resolve(self, token: str | None) -> Principal:
        """Like ``authenticate``, but a request with no session is the built-in owner in open
        mode and ``NotAuthenticatedError`` otherwise."""
        ...

    async def authenticate_token(self, secret: str | None) -> Principal | None:
        """The API token a bearer secret belongs to, or None (unknown, expired, revoked, or its
        owner's account ended). Never raises for a bad secret."""
        ...

    def require_scope(self, principal: Principal, scope: str) -> None:
        """``InsufficientScopeError`` unless ``principal`` may do what ``scope`` stands for.
        A session may do anything; a token only what it was given."""
        ...

    async def create_token(
        self, principal: Principal, name: str, scopes: Iterable[str], *, ttl: float | None = None
    ) -> IssuedToken:
        """A new token for a signed-in member. Only a session may ask: a token cannot make
        tokens. ``ttl`` is seconds (the ``auth_token_ttl`` setting when left out)."""
        ...

    async def tokens(self, principal: Principal) -> tuple[TokenRecord, ...]: ...

    async def revoke_token(self, principal: Principal, token_id: str) -> None: ...

    async def logout(self, principal: Principal) -> None: ...

    async def sessions(self, principal: Principal) -> tuple[SessionRecord, ...]: ...

    async def revoke_session(self, principal: Principal, session_id: str) -> None: ...

    async def delete_account(self, principal: Principal) -> Removal: ...

    async def purge(self, *, limit: int = 50) -> PurgeReport: ...

    def stats(self) -> AuthStats: ...


__all__ = [
    "AccountStore",
    "AuthProtocol",
    "AuthSettings",
    "OAuthHttp",
    "OAuthProvider",
    "OwnerEraser",
    "ProviderFactory",
]
