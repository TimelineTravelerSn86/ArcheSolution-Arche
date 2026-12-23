"""The auth module's reserved settings (``AuthConfig(None)`` gives the defaults).

All are read live (a change applies to the next request), except what is read once when the
app is built: ``auth_allowed_origins`` and the front-end and public URLs also feed the CORS
rules, which are fixed at start-up.

Secrets (``auth_*_client_secret``) belong in the environment or ``.env``, never in
``arche.toml``; settings hide their values in logs and ``explain``.
"""

from __future__ import annotations

import re

from arche.core import SettingRef, SettingsView
from arche.core.casts import non_negative_float, one_of, positive_float, positive_int, to_bool
from nixstudio.auth.network import Proxies, trusted_proxies
from nixstudio.auth.redirects import (
    callback_url,
    login_url,
    loopback_aliases,
    normalise_origins,
    normalise_url,
    origin_of,
)

_COOKIE_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _url(value: object) -> str:
    return normalise_url(str(value))


def _origins(value: object) -> str:
    return normalise_origins(str(value))


def _cookie_name(value: object) -> str:
    text = str(value).strip()
    if _COOKIE_NAME.fullmatch(text) is None:
        raise ValueError("must be 1 to 64 letters, digits, '-' or '_'")
    return text


def _text(value: object) -> str:
    return str(value).strip()


class AuthConfig(SettingsView):
    mode = SettingRef(
        "auth_mode",
        "required",
        one_of("required", "open"),
        '"required": every request needs a signed-in session. "open": nobody has to sign in; '
        "anonymous requests act as the built-in owner `demo` (for one person on their own "
        "machine). Never use open mode where others can reach the server.",
    )
    public_url = SettingRef(
        "auth_public_url",
        "http://localhost:8000",
        _url,
        "Where browsers reach this API. Sign-in providers send people back to "
        "<this>/api/auth/callback/<provider>.",
    )
    frontend_url = SettingRef(
        "auth_frontend_url",
        "http://localhost:5173",
        _url,
        "Where the browser app lives: where people land after signing in, and a site that may "
        "call the API.",
    )
    allowed_origins = SettingRef(
        "auth_allowed_origins",
        "",
        _origins,
        "More sites that may call the API from a browser, comma-separated "
        "(https://app.example.com). The front end and this API are always allowed.",
    )
    cookie_name = SettingRef(
        "auth_cookie_name", "nixstudio_session", _cookie_name, "Name of the session cookie."
    )
    cookie_secure = SettingRef(
        "auth_cookie_secure",
        "auto",
        one_of("auto", "always", "never"),
        'Send cookies only over HTTPS: "always", "never", or "auto" (when auth_public_url is '
        "https).",
    )
    cookie_samesite = SettingRef(
        "auth_cookie_samesite",
        "lax",
        one_of("lax", "strict", "none"),
        'SameSite of the session cookie. "lax" suits a front end on the same site as the API '
        '(localhost:5173 and localhost:8000, app.x.com and api.x.com). "none" is for another '
        "site entirely and forces secure cookies.",
    )
    session_ttl = SettingRef(
        "auth_session_ttl",
        604_800.0,
        positive_float,
        "Seconds a signed-in session lasts after it was last used (7 days).",
    )
    session_max_age = SettingRef(
        "auth_session_max_age",
        2_592_000.0,
        positive_float,
        "Seconds after which a session ends however often it is used (30 days).",
    )
    session_touch_interval = SettingRef(
        "auth_session_touch_interval",
        300.0,
        non_negative_float,
        "A session's last-use time (and so its expiry) is renewed at most this often, to "
        "keep reads from becoming writes.",
    )
    max_sessions = SettingRef(
        "auth_max_sessions", 10, positive_int, "Signed-in browsers per account; the oldest goes."
    )
    token_ttl = SettingRef(
        "auth_token_ttl",
        7_776_000.0,
        positive_float,
        "Seconds a new API token lasts unless its owner asks for less (90 days).",
    )
    token_max_ttl = SettingRef(
        "auth_token_max_ttl",
        31_536_000.0,
        positive_float,
        "The longest an API token may be made to last (365 days). Tokens always end.",
    )
    max_tokens = SettingRef(
        "auth_max_tokens", 20, positive_int, "API tokens per account; revoke one to make another."
    )
    login_ttl = SettingRef(
        "auth_login_ttl",
        600.0,
        positive_float,
        "Seconds a started sign-in stays valid before the provider must send the person back.",
    )
    max_pending_logins = SettingRef(
        "auth_max_pending_logins",
        2000,
        positive_int,
        "Sign-ins that may be in progress at once; beyond that new ones are turned away.",
    )
    demo_enabled = SettingRef(
        "auth_demo_enabled",
        True,
        to_bool,
        "Let anyone start a throw-away demo account without signing in with a provider.",
    )
    demo_password = SettingRef(
        "auth_demo_password",
        "",
        _text,
        "If set, starting a demo account needs this password (a private demo). Empty: anyone "
        "may, within the fair-use limits.",
    )
    trusted_proxies = SettingRef(
        "auth_trusted_proxies",
        Proxies(),
        trusted_proxies,
        "Addresses or networks of the reverse proxies in front of this server, separated by "
        "commas (`unix` if they reach it over a unix socket). Only requests from these are "
        "believed when they say who the client is (X-Forwarded-For). Behind a proxy this MUST "
        "be set, or every person looks like the proxy and shares one fair-use allowance.",
    )
    demo_ttl = SettingRef(
        "auth_demo_ttl",
        86_400.0,
        positive_float,
        "Seconds a demo account lasts. When it ends, so do its notebooks and terminals.",
    )
    demo_max_accounts = SettingRef(
        "auth_demo_max_accounts",
        200,
        positive_int,
        "Demo accounts that may exist at once; beyond that new ones are refused.",
    )
    purge_interval = SettingRef(
        "auth_purge_interval",
        300.0,
        non_negative_float,
        "Seconds between clean-ups of expired sessions, sign-ins and demo accounts, which "
        "run alongside requests (0 = every time).",
    )
    http_timeout = SettingRef(
        "auth_http_timeout",
        10.0,
        positive_float,
        "Seconds to wait for Google or GitHub when finishing a sign-in.",
    )
    google_client_id = SettingRef(
        "auth_google_client_id", "", _text, "Google OAuth client id (empty: Google is off)."
    )
    google_client_secret = SettingRef(
        "auth_google_client_secret", "", _text, "Google OAuth client secret."
    )
    github_client_id = SettingRef(
        "auth_github_client_id", "", _text, "GitHub OAuth app client id (empty: GitHub is off)."
    )
    github_client_secret = SettingRef(
        "auth_github_client_secret", "", _text, "GitHub OAuth app client secret."
    )

    # -- derived from the settings above (not settings themselves) ----------------------
    @property
    def origins(self) -> tuple[str, ...]:
        """Every site whose browser requests are trusted: the front end, this API and the
        extra origins, plus the loopback twin (``localhost`` / ``127.0.0.1``) of each."""
        found = [
            origin
            for url in (self.frontend_url, self.public_url)
            if (origin := origin_of(url)) is not None
        ]
        found += [origin for origin in self.allowed_origins.split(",") if origin]
        found += [alias for origin in found for alias in loopback_aliases(origin)]
        return tuple(dict.fromkeys(found))

    @property
    def secure(self) -> bool:
        """Whether cookies are marked Secure."""
        if self.cookie_samesite == "none" or self.cookie_secure == "always":
            return True
        if self.cookie_secure == "never":
            return False
        return self.public_url.startswith("https://")

    def callback(self, provider: str) -> str:
        return callback_url(self.public_url, provider)

    def login(self, provider: str) -> str:
        return login_url(self.public_url, provider)
