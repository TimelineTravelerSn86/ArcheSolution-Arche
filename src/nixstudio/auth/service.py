"""The auth service: who is asking, how people sign in, and what a session is worth.

Three ways in. A person signs in with Google or GitHub (OAuth authorization code flow with
PKCE: ``begin_login`` sends them off, ``complete_login`` takes them back and opens a session).
Anyone may start a short-lived demo account. And in ``open`` mode nobody has to: a request with
no session is the built-in owner. Whichever way, the result is a ``Principal`` whose ``owner``
is what every other module keys its data by.

A session is a random secret held in the browser's cookie; the database keeps only its hash.
Programs use API tokens instead: a secret sent as ``Authorization: Bearer``, limited to the
scopes it was given (``read``, ``write``, ``run``) and always ending on its own. A token acts as
its owner but can never manage tokens, sessions or the account: only a session can.

Each unit of work (validation plus one transaction) runs on a worker thread through
``DatabaseProtocol.run``, so sqlite never blocks the event loop; the calls to Google and GitHub
are awaited outside any transaction.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from typing import Any

from arche.core import DeferredLogger, LogTarget
from arche.ext.database import DatabaseProtocol
from arche.telemetry import Sample, TelemetryProtocol
from nixstudio.auth.cookies import CookieSpec
from nixstudio.auth.errors import (
    AuthBusyError,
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
from nixstudio.auth.models import (
    BUILTIN_OWNER,
    SAFE_METHODS,
    SCOPES,
    AuthStats,
    AuthStatus,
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
)
from nixstudio.auth.network import client_address
from nixstudio.auth.properties import AuthConfig
from nixstudio.auth.protocols import (
    AccountStore,
    OAuthHttp,
    OAuthProvider,
    OwnerEraser,
    ProviderFactory,
)
from nixstudio.auth.redirects import safe_redirect, with_query
from nixstudio.auth.tokens import (
    TOKEN_PREFIX,
    hash_token,
    new_id,
    new_token,
    pkce_challenge,
    same,
)

MAX_TOKEN_CHARS = 256  # longer is not one of ours: do not even look it up
MAX_TOKEN_NAME = 80
MAX_AGENT_CHARS = 200
DEMO_NAME = "Demo contributor"
BUILTIN_USER = User(
    id=BUILTIN_OWNER,
    kind=UserKind.BUILTIN,
    provider="builtin",
    subject=BUILTIN_OWNER,
    name="Local user",
    email=None,
    avatar_url=None,
    created_at=0.0,
    last_login_at=0.0,
    expires_at=None,
)


class AuthService:
    """Implements ``AuthProtocol``."""

    def __init__(
        self,
        config: AuthConfig,
        providers: Mapping[str, ProviderFactory],
        *,
        database: DatabaseProtocol | None = None,
        store: AccountStore | None = None,
        http: OAuthHttp | None = None,
        erasers: Iterable[OwnerEraser] = (),
        logger: LogTarget | None = None,
        clock: Callable[[], float] = time.time,
        token: Callable[[int], str] = new_token,
        identifier: Callable[[], str] = new_id,
    ) -> None:
        self._config = config
        self._factories = dict(providers)
        self._db = database
        self._store = store
        self._http = http
        self._erasers: dict[str, OwnerEraser] = {eraser.name: eraser for eraser in erasers}
        self._clock = clock
        self._token = token
        self._identifier = identifier
        self._last_purge = float("-inf")
        self._log = DeferredLogger()
        self._events: Any = None
        if logger is not None:
            self._log.attach(logger)

    # -- wiring (modules may be connected after the service exists) -------------------
    def use_telemetry(self, telemetry: TelemetryProtocol) -> None:
        """Count sign-ins, demo accounts and tokens, and report how many accounts exist."""
        if self._events is not None:
            return
        self._events = telemetry.counter(
            "nixstudio_auth_events_total",
            "Sign-ins by provider, demo accounts started, API tokens made and revoked.",
            ("event",),
        )
        telemetry.collect(self._account_samples)

    def _count(self, event: str) -> None:
        if self._events is not None:
            self._events.inc(event=event)

    async def _account_samples(self) -> list[Sample]:
        """How many of each exist, read from the database at the moment of a scrape."""
        try:
            _, store = self._storage()
        except Exception:
            return []  # no storage yet: nothing to report
        stats = await self._io(store.stats)
        return [
            Sample(
                "nixstudio_accounts",
                stats.users - stats.demo_users,
                {"kind": "member"},
                "Accounts.",
            ),
            Sample("nixstudio_accounts", stats.demo_users, {"kind": "demo"}),
            Sample("nixstudio_sessions", stats.sessions, help="Signed-in sessions."),
            Sample("nixstudio_api_tokens", stats.tokens, help="API tokens that exist."),
        ]

    def attach_logger(self, logger: LogTarget) -> None:
        self._log.attach(logger)

    def use_storage(self, database: DatabaseProtocol, store: AccountStore) -> None:
        self._db, self._store = database, store

    def use_http(self, http: OAuthHttp | None) -> None:
        self._http = http

    def add_eraser(self, eraser: OwnerEraser) -> None:
        """Include another module's data in what deleting an account erases (replaces an
        eraser of the same name)."""
        self._erasers[eraser.name] = eraser

    def _storage(self) -> tuple[DatabaseProtocol, AccountStore]:
        if self._db is None or self._store is None:
            raise AuthUnavailableError("the database is not connected")
        return self._db, self._store

    async def _io(self, fn: Callable[..., Any], /, *args: Any) -> Any:
        db, _ = self._storage()
        return await db.run(fn, *args)

    # -- configuration views ----------------------------------------------------------
    @property
    def mode(self) -> str:
        return self._config.mode

    @property
    def cookie_name(self) -> str:
        return self._config.cookie_name

    @property
    def binding_cookie_name(self) -> str:
        return f"{self._config.cookie_name}_login"

    def origins(self) -> tuple[str, ...]:
        return self._config.origins

    def providers(self) -> tuple[ProviderInfo, ...]:
        found: list[ProviderInfo] = []
        for name, factory in self._factories.items():
            provider = factory(self._config)
            if provider is not None:
                found.append(ProviderInfo(name, provider.label, self._config.login(name)))
        return tuple(found)

    def status(self) -> AuthStatus:
        config = self._config
        return AuthStatus(
            mode=config.mode,
            providers=self.providers(),
            demo_enabled=config.demo_enabled,
            demo_ttl=config.demo_ttl,
            secure_cookies=config.secure,
            demo_needs_password=bool(config.demo_password),
        )

    def stats(self) -> AuthStats:
        _, store = self._storage()
        return store.stats()

    def _provider(self, name: str) -> OAuthProvider:
        factory = self._factories.get(name)
        provider = factory(self._config) if factory is not None else None
        if provider is None:
            raise UnknownProviderError(f"signing in with {name!r} is not available")
        return provider

    # -- browser safety ---------------------------------------------------------------
    def check_origin(self, method: str, origin: str | None) -> None:
        """Browsers add an ``Origin`` header to a request that changes something, naming the
        site that made it. If a site we do not trust made it (another tab trying to use the
        visitor's cookie, or to reach a server on their own machine), refuse. Safe methods
        and requests with no ``Origin`` (curl, another server) are not browser attacks."""
        if method.upper() in SAFE_METHODS or origin is None:
            return
        if origin not in self._config.origins:
            raise OriginNotAllowedError("requests from that site are not allowed")

    def safe_redirect(self, target: str | None) -> str | None:
        config = self._config
        return safe_redirect(target, frontend_url=config.frontend_url, origins=config.origins)

    def failure_redirect(self, code: str) -> str:
        return with_query(self._config.frontend_url, auth_error=code)

    # -- cookies ----------------------------------------------------------------------
    def session_cookie(self, token: str, max_age: int) -> CookieSpec:
        config = self._config
        return CookieSpec(
            config.cookie_name, token, max_age, "/", config.secure, config.cookie_samesite
        )

    def clear_session_cookie(self) -> CookieSpec:
        return self.session_cookie("", 0)

    def binding_cookie(self, value: str) -> CookieSpec:
        """Kept only while signing in, and only sent to the sign-in routes. ``lax`` so that it
        comes back when the provider sends the browser to the callback."""
        config = self._config
        return CookieSpec(
            self.binding_cookie_name,
            value,
            int(config.login_ttl),
            "/api/auth",
            config.secure,
            "lax",
        )

    def clear_binding_cookie(self) -> CookieSpec:
        return self.binding_cookie("").expired()

    # -- signing in with a provider ---------------------------------------------------
    async def begin_login(self, provider: str, redirect: str | None = None) -> LoginStart:
        config = self._config
        oauth = self._provider(provider)
        await self._maybe_purge()
        now = self._clock()
        state, verifier, binding = self._token(32), self._token(48), self._token(32)
        flow = LoginFlow(
            state_hash=hash_token(state),
            provider=provider,
            verifier=verifier,
            binding_hash=hash_token(binding),
            redirect=self.safe_redirect(redirect) or "",
            created_at=now,
            expires_at=now + config.login_ttl,
        )
        limit = config.max_pending_logins

        def unit() -> None:
            db, store = self._storage()
            with db.transaction():
                if store.count_flows() >= limit:
                    raise AuthBusyError("too many sign-ins are in progress; try again shortly")
                store.add_flow(flow)

        await self._io(unit)
        url = oauth.authorize_url(
            redirect_uri=config.callback(provider),
            state=state,
            challenge=pkce_challenge(verifier),
        )
        return LoginStart(url, binding, int(config.login_ttl))

    async def complete_login(
        self,
        provider: str,
        *,
        code: str,
        state: str,
        binding: str,
        agent: str = "",
        error: str | None = None,
    ) -> LoginResult:
        config = self._config
        oauth = self._provider(provider)
        # the started sign-in is used up first, whatever happens next: it can be finished once
        flow = await self._take_flow(state) if state else None
        if error:
            self._log.info("sign-in refused by the person or the provider", provider=provider)
            raise LoginError("denied", "sign-in was cancelled or refused")
        if flow is None or flow.provider != provider or flow.expires_at <= self._clock():
            raise LoginError("invalid", "this sign-in expired or was already used")
        if not code or not binding or not same(hash_token(binding), flow.binding_hash):
            raise LoginError("invalid", "this sign-in was not started in this browser")
        try:
            identity = await oauth.identity(
                self._need_http(),
                code=code,
                verifier=flow.verifier,
                redirect_uri=config.callback(provider),
            )
        except ProviderError as exc:
            self._log.warning("provider refused a sign-in", provider=provider, reason=str(exc))
            raise LoginError("provider", str(exc)) from exc
        now = self._clock()
        user, token, session = await self._io(self._sign_in, provider, identity, agent, now)
        self._count(f"login.{provider}")
        self._log.info("signed in", provider=provider, user=user.id)
        return LoginResult(
            user=user,
            token=token,
            session=session,
            redirect=flow.redirect or config.frontend_url,
            max_age=int(config.session_max_age),  # the server ends it sooner if it is not used
        )

    def _need_http(self) -> OAuthHttp:
        if self._http is None:
            raise AuthUnavailableError("no HTTP client is connected to finish a sign-in")
        return self._http

    async def _take_flow(self, state: str) -> LoginFlow | None:
        _, store = self._storage()
        found: LoginFlow | None = await self._io(store.take_flow, hash_token(state))
        return found

    def _sign_in(
        self, provider: str, identity: ProviderIdentity, agent: str, now: float
    ) -> tuple[User, str, SessionRecord]:
        """Find or create the account and open its session (one transaction, on a worker)."""
        config = self._config
        db, store = self._storage()
        with db.transaction():
            user = store.find_identity(provider, identity.subject)
            if user is None:
                user = User(
                    id=f"u-{self._identifier()}",
                    kind=UserKind.MEMBER,
                    provider=provider,
                    subject=identity.subject,
                    name=identity.name,
                    email=identity.email,
                    avatar_url=identity.avatar_url,
                    created_at=now,
                    last_login_at=now,
                    expires_at=None,
                )
                store.create_user(user)
            else:  # the provider's word about the person's name and picture is the newest
                user = replace(
                    user,
                    name=identity.name,
                    email=identity.email,
                    avatar_url=identity.avatar_url,
                    last_login_at=now,
                )
                store.update_user(user)
            expires = now + min(config.session_ttl, config.session_max_age)
            token, record = self._open_session(store, user, agent, now, expires)
            store.trim_sessions(user.id, config.max_sessions)
        return user, token, record

    def _open_session(
        self, store: AccountStore, user: User, agent: str, now: float, expires: float
    ) -> tuple[str, SessionRecord]:
        token = self._token(32)
        shown = "".join(char for char in agent if char.isprintable())[:MAX_AGENT_CHARS]
        record = SessionRecord(self._identifier(), user.id, shown, now, now, expires)
        store.add_session(record, hash_token(token))
        return token, record

    # -- demo accounts ----------------------------------------------------------------
    def client_address(self, peer: str | None, forwarded_for: str | None) -> str:
        return client_address(peer, forwarded_for, self._config.trusted_proxies)

    async def demo_login(self, *, agent: str = "", password: str | None = None) -> LoginResult:
        config = self._config
        if not config.demo_enabled:
            raise DemoDisabledError("demo accounts are switched off on this server")
        required = config.demo_password
        if required and not same(password or "", required):
            raise DemoPasswordError("this server asks for a password to start a demo account")
        await self._maybe_purge()
        now = self._clock()
        ttl, limit = config.demo_ttl, config.demo_max_accounts

        def unit() -> tuple[User, str, SessionRecord]:
            db, store = self._storage()
            with db.transaction():
                if store.count_users(UserKind.DEMO) >= limit:
                    raise DemoLimitError("too many demo accounts exist right now; try later")
                identifier = f"demo-{self._identifier()}"
                user = User(
                    id=identifier,
                    kind=UserKind.DEMO,
                    provider="demo",
                    subject=identifier,
                    name=DEMO_NAME,
                    email=None,
                    avatar_url=None,
                    created_at=now,
                    last_login_at=now,
                    expires_at=now + ttl,
                )
                store.create_user(user)
                token, record = self._open_session(store, user, agent, now, now + ttl)
            return user, token, record

        user, token, session = await self._io(unit)
        self._count("demo_created")
        self._log.info("demo account created", user=user.id)
        return LoginResult(user, token, session, config.frontend_url, max(1, int(ttl)))

    # -- who is asking ----------------------------------------------------------------
    async def authenticate(self, token: str | None) -> Principal | None:
        if not token or len(token) > MAX_TOKEN_CHARS:
            return None
        found: Principal | None = await self._io(self._lookup, hash_token(token), self._clock())
        return found

    def _lookup(self, token_hash: str, now: float) -> Principal | None:
        config = self._config
        _, store = self._storage()
        pair = store.lookup(token_hash)
        if pair is None:
            return None
        record, user = pair
        member = user.kind is UserKind.MEMBER
        too_old = member and record.created_at + config.session_max_age <= now
        ended = user.expires_at is not None and user.expires_at <= now
        if record.expires_at <= now or ended or too_old:
            store.delete_session(user.id, record.id)
            return None
        if member and now - record.last_seen_at >= config.session_touch_interval:
            # a session in use does not run out; one left alone does (but never past its cap)
            expires = min(now + config.session_ttl, record.created_at + config.session_max_age)
            store.touch_session(record.id, now, expires)
            record = replace(record, last_seen_at=now, expires_at=expires)
        return Principal(user, record)

    async def resolve(self, token: str | None) -> Principal:
        principal = await self.authenticate(token)
        if principal is not None:
            return principal
        if self._config.mode == "open":
            return Principal(BUILTIN_USER)
        raise NotAuthenticatedError("sign in to continue")

    # -- API tokens -------------------------------------------------------------------
    async def authenticate_token(self, secret: str | None) -> Principal | None:
        if (
            not secret
            or len(secret) > MAX_TOKEN_CHARS
            or not secret.startswith(TOKEN_PREFIX)  # a session secret is not looked up here
        ):
            return None
        found: Principal | None = await self._io(
            self._lookup_token, hash_token(secret), self._clock()
        )
        return found

    def _lookup_token(self, token_hash: str, now: float) -> Principal | None:
        _, store = self._storage()
        pair = store.lookup_token(token_hash)
        if pair is None:
            return None
        record, user = pair
        ended = user.expires_at is not None and user.expires_at <= now
        if record.expires_at <= now or ended:
            store.delete_token(user.id, record.id)
            return None
        last = record.last_used_at
        if last is None or now - last >= self._config.session_touch_interval:
            store.touch_token(record.id, now)  # "last used" without a write on every request
            record = replace(record, last_used_at=now)
        return Principal(user, token=record)

    def require_scope(self, principal: Principal, scope: str) -> None:
        if not principal.allows(scope):
            raise InsufficientScopeError(scope)

    @staticmethod
    def _session_only(principal: Principal) -> None:
        """Managing tokens, sessions and the account is for a person at a browser: a token,
        which a script holds and a leak exposes, must not be able to mint more of itself."""
        if principal.token is not None:
            raise TokenNotAllowedError(
                "an API token cannot manage tokens, sessions or the account; sign in with a browser"
            )

    async def create_token(
        self, principal: Principal, name: str, scopes: Iterable[str], *, ttl: float | None = None
    ) -> IssuedToken:
        self._session_only(principal)
        if principal.user.kind is not UserKind.MEMBER:
            raise TokenNotAllowedError(
                "API tokens belong to signed-in members: demo and local accounts cannot have them"
            )
        config = self._config
        shown = "".join(char for char in " ".join(name.split()) if char.isprintable())
        shown = shown[:MAX_TOKEN_NAME].strip()
        if not shown:
            raise InvalidTokenRequestError("give the token a name, so that you can recognise it")
        wanted = set(scopes)
        unknown = sorted(wanted - set(SCOPES))
        if unknown or not wanted:
            raise InvalidTokenRequestError(
                f"unknown scope {unknown[0]!r}; choose from {', '.join(SCOPES)}"
                if unknown
                else f"choose at least one scope from {', '.join(SCOPES)}"
            )
        longest = config.token_max_ttl
        lifetime = min(config.token_ttl, longest) if ttl is None else float(ttl)
        if lifetime <= 0 or lifetime > longest:
            raise InvalidTokenRequestError(
                f"a token lasts at least a moment and at most {longest / 86_400:g} days"
            )
        now = self._clock()
        secret = TOKEN_PREFIX + self._token(32)
        record = TokenRecord(
            id=self._identifier(),
            user_id=principal.user.id,
            name=shown,
            scopes=tuple(scope for scope in SCOPES if scope in wanted),
            hint=secret[-4:],
            created_at=now,
            last_used_at=None,
            expires_at=now + lifetime,
        )
        limit = config.max_tokens

        def unit() -> None:
            db, store = self._storage()
            with db.transaction():
                if store.count_tokens(record.user_id) >= limit:
                    raise TokenLimitError(
                        f"this account already has {limit} API tokens; revoke one first"
                    )
                store.add_token(record, hash_token(secret))

        await self._io(unit)
        self._count("token_created")
        self._log.info(
            "api token created", user=record.user_id, token=record.id, scopes=list(record.scopes)
        )  # never the secret
        return IssuedToken(record, secret)

    async def tokens(self, principal: Principal) -> tuple[TokenRecord, ...]:
        self._session_only(principal)
        if principal.user.kind is not UserKind.MEMBER:
            return ()
        _, store = self._storage()
        found: tuple[TokenRecord, ...] = await self._io(store.tokens_of, principal.user.id)
        return found

    async def revoke_token(self, principal: Principal, token_id: str) -> None:
        self._session_only(principal)
        _, store = self._storage()
        gone: bool = await self._io(store.delete_token, principal.user.id, token_id)
        if not gone:
            raise AuthTokenNotFoundError(f"no API token {token_id!r}")
        self._count("token_revoked")
        self._log.info("api token revoked", user=principal.user.id, token=token_id)

    # -- sessions and accounts --------------------------------------------------------
    async def logout(self, principal: Principal) -> None:
        if principal.session is None:
            return
        _, store = self._storage()
        await self._io(store.delete_session, principal.user.id, principal.session.id)
        self._log.info("signed out", user=principal.user.id)

    async def sessions(self, principal: Principal) -> tuple[SessionRecord, ...]:
        self._session_only(principal)
        if principal.user.kind is UserKind.BUILTIN:
            return ()
        _, store = self._storage()
        found: tuple[SessionRecord, ...] = await self._io(store.sessions_of, principal.user.id)
        return found

    async def revoke_session(self, principal: Principal, session_id: str) -> None:
        self._session_only(principal)
        _, store = self._storage()
        gone: bool = await self._io(store.delete_session, principal.user.id, session_id)
        if not gone:
            raise AuthSessionNotFoundError(f"no signed-in session {session_id!r}")
        self._log.info("session revoked", user=principal.user.id, session=session_id)

    async def delete_account(self, principal: Principal) -> Removal:
        """Erase the person's data everywhere, then the account. If any store cannot erase,
        the account stays so that they can try again; nothing is left without an owner."""
        self._session_only(principal)
        if principal.user.kind is UserKind.BUILTIN:
            raise NotAuthenticatedError("the built-in local user has no account to delete")
        removal = await self._remove(principal.user.id)
        self._log.info("account deleted", user=principal.user.id, erased=dict(removal.erased))
        return removal

    async def _remove(self, user_id: str) -> Removal:
        erased: dict[str, int] = {}
        for name, eraser in list(self._erasers.items()):
            try:
                erased[name] = await eraser.erase_owner(user_id)
            except Exception as exc:
                self._log.error(
                    "could not erase an account's data", owner=user_id, store=name, error=repr(exc)
                )
                raise AuthUnavailableError(
                    f"could not remove all of the {name}; the account was kept so that you "
                    "can try again"
                ) from exc
        _, store = self._storage()
        await self._io(store.delete_user, user_id)
        return Removal(user_id, erased)

    # -- tidying up -------------------------------------------------------------------
    async def purge(self, *, limit: int = 50) -> PurgeReport:
        """Remove what has run out: sessions, API tokens, started sign-ins, and demo accounts
        (with all their data). A demo account whose data cannot be erased is left for the next
        time."""
        now = self._clock()
        _, store = self._storage()

        def sweep() -> tuple[int, int, int, tuple[str, ...]]:
            return (
                store.delete_expired_sessions(now),
                store.delete_expired_flows(now),
                store.delete_expired_tokens(now),
                store.expired_users(now, limit),
            )

        sessions, logins, tokens, expired = await self._io(sweep)
        accounts = 0
        for user_id in expired:
            try:
                await self._remove(user_id)
            except AuthUnavailableError:
                continue
            accounts += 1
        if sessions or logins or accounts or tokens:
            self._log.debug(
                "expired entries removed",
                sessions=sessions,
                logins=logins,
                accounts=accounts,
                tokens=tokens,
            )
        return PurgeReport(sessions, logins, accounts, tokens)

    async def _maybe_purge(self) -> None:
        """Tidy up alongside a sign-in, at most every ``auth_purge_interval`` seconds. Never
        lets a failure get in the way of the sign-in itself."""
        now = self._clock()
        if now - self._last_purge < self._config.purge_interval:
            return
        self._last_purge = now
        try:
            await self.purge()
        except Exception as exc:
            self._log.error("clean-up failed", error=repr(exc))
