"""Plain data of the auth module. No framework types, no storage details."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

#: The owner of everything created while nobody has to sign in (``auth_mode = "open"``). It is
#: the same name the notebooks used before sign-in existed, so that data stays reachable.
BUILTIN_OWNER = "demo"

#: Methods that only look. A request with any other method changes something.
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})

#: What an API token can be allowed to do. They are independent: ``run`` does not include
#: ``read`` or ``write``. A browser session is not limited by them (and is the only thing that
#: can manage tokens, sessions and the account).
SCOPE_READ = "read"  # look at anything of the owner's (every request that only reads)
SCOPE_WRITE = "write"  # create, change and delete the owner's things, without running code
SCOPE_RUN = "run"  # run code: cells, the stateless runner, terminal commands
SCOPES = (SCOPE_READ, SCOPE_WRITE, SCOPE_RUN)


def scope_for_method(method: str) -> str:
    """The scope a request needs unless its route says otherwise (see ``api.deps``)."""
    return SCOPE_READ if method.upper() in SAFE_METHODS else SCOPE_WRITE


class UserKind(StrEnum):
    MEMBER = "member"  # signed in with Google or GitHub; the account stays until deleted
    DEMO = "demo"  # a throw-away account that expires, with everything in it
    BUILTIN = "builtin"  # the one shared owner of open mode; never stored


@dataclass(frozen=True, slots=True)
class User:
    id: str  # what every other module calls the "owner"
    kind: UserKind
    provider: str  # "google", "github", "demo" or "builtin"
    subject: str  # the account's id at that provider
    name: str
    email: str | None
    avatar_url: str | None
    created_at: float
    last_login_at: float
    expires_at: float | None  # set for demo accounts only

    def to_dict(self) -> dict[str, Any]:
        """What the API shows. The provider's own id for the person stays inside."""
        return {
            "id": self.id,
            "kind": str(self.kind),
            "provider": self.provider,
            "name": self.name,
            "email": self.email,
            "avatar_url": self.avatar_url,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }


@dataclass(frozen=True, slots=True)
class SessionRecord:
    """One signed-in browser. The secret it is known by is never stored, only its hash."""

    id: str
    user_id: str
    agent: str  # the browser's User-Agent, shortened: lets people recognise their devices
    created_at: float
    last_seen_at: float
    expires_at: float

    def to_dict(self, *, current: bool = False) -> dict[str, Any]:
        return {
            "id": self.id,
            "agent": self.agent,
            "created_at": self.created_at,
            "last_seen_at": self.last_seen_at,
            "expires_at": self.expires_at,
            "current": current,
        }


@dataclass(frozen=True, slots=True)
class TokenRecord:
    """One API token: a secret for programs (scripts, CI) that acts as its owner within its
    scopes and ends on its own. Like a session, it is known by a secret that is never stored,
    only its hash; ``hint`` (the last four characters) lets the owner recognise it in a list."""

    id: str
    user_id: str
    name: str
    scopes: tuple[str, ...]
    hint: str
    created_at: float
    last_used_at: float | None
    expires_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "scopes": list(self.scopes),
            "hint": self.hint,
            "created_at": self.created_at,
            "last_used_at": self.last_used_at,
            "expires_at": self.expires_at,
        }


@dataclass(frozen=True, slots=True)
class IssuedToken:
    """A token that was just created. This is the only time its secret exists in the clear."""

    record: TokenRecord
    secret: str

    def to_dict(self) -> dict[str, Any]:
        return {**self.record.to_dict(), "token": self.secret}


@dataclass(frozen=True, slots=True)
class Principal:
    """Who is asking: the user, and what proved it: a session (none in open mode) or an API
    token. A token limits what the request may do; a session does not."""

    user: User
    session: SessionRecord | None = None
    token: TokenRecord | None = None

    @property
    def owner(self) -> str:
        return self.user.id

    def allows(self, scope: str) -> bool:
        return self.token is None or scope in self.token.scopes


@dataclass(frozen=True, slots=True)
class ProviderIdentity:
    """What a provider says about the person who just signed in. ``email`` is set only when
    the provider vouches that the person controls it."""

    subject: str
    name: str
    email: str | None = None
    avatar_url: str | None = None


@dataclass(frozen=True, slots=True)
class ProviderInfo:
    id: str
    label: str
    login_url: str

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "label": self.label, "login_url": self.login_url}


@dataclass(frozen=True, slots=True)
class HttpReply:
    """What an identity provider answered: the status and the JSON body (None if it had none)."""

    status: int
    data: Any = None


@dataclass(frozen=True, slots=True)
class LoginFlow:
    """A sign-in that has started and is waiting for the provider to send the person back."""

    state_hash: str
    provider: str
    verifier: str  # the PKCE secret: proves the one who finishes is the one who started
    binding_hash: str  # hash of the secret kept in the starter's browser
    redirect: str  # where to send the browser afterwards ("" for the default)
    created_at: float
    expires_at: float


@dataclass(frozen=True, slots=True)
class LoginStart:
    """Where to send the browser, and the secret to keep in it until it comes back."""

    url: str
    binding: str
    max_age: int


@dataclass(frozen=True, slots=True)
class LoginResult:
    """A finished sign-in: the person, the secret that identifies the new session, and where
    the browser goes next."""

    user: User
    token: str
    session: SessionRecord
    redirect: str
    max_age: int

    def to_dict(self) -> dict[str, Any]:
        return {"user": self.user.to_dict(), "expires_at": self.session.expires_at}


@dataclass(frozen=True, slots=True)
class AuthStatus:
    """How people can sign in right now (read from the settings each time)."""

    mode: str
    providers: tuple[ProviderInfo, ...]
    demo_enabled: bool
    demo_ttl: float
    secure_cookies: bool
    demo_needs_password: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "providers": [provider.to_dict() for provider in self.providers],
            "demo": {
                "enabled": self.demo_enabled,
                "ttl": self.demo_ttl,
                "needs_password": self.demo_needs_password,
            },
        }


@dataclass(frozen=True, slots=True)
class AuthStats:
    users: int
    demo_users: int
    sessions: int
    pending_logins: int
    tokens: int = 0


@dataclass(frozen=True, slots=True)
class Removal:
    """An account that was deleted, and how much each store erased of its data."""

    user_id: str
    erased: Mapping[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"erased": dict(self.erased)}


@dataclass(frozen=True, slots=True)
class PurgeReport:
    sessions: int
    logins: int
    accounts: int
    tokens: int = 0
