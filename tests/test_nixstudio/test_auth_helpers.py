"""The pure parts of the auth module: secrets, redirects, origins, cookies and settings."""

import re
from types import SimpleNamespace

import pytest

from arche.core import protocol_members
from nixstudio.auth import AuthConfig, AuthSettings, CookieSpec
from nixstudio.auth.redirects import (
    callback_url,
    login_url,
    loopback_aliases,
    normalise_origins,
    normalise_url,
    origin_of,
    safe_redirect,
    with_query,
)
from nixstudio.auth.tokens import hash_token, new_id, new_token, pkce_challenge, same

FRONT = "http://localhost:5173"
ORIGINS = (FRONT, "https://app.example.com")


# -- secrets ------------------------------------------------------------------------------
def test_the_pkce_challenge_matches_the_example_in_rfc_7636():
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert pkce_challenge(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_secrets_are_random_url_safe_and_long_enough():
    tokens = {new_token() for _ in range(50)}
    assert len(tokens) == 50 and all(re.fullmatch(r"[A-Za-z0-9_-]{43}", t) for t in tokens)
    assert len(new_token(48)) == 64
    assert re.fullmatch(r"[0-9a-f]{16}", new_id()) and new_id() != new_id()


def test_what_is_stored_of_a_secret_is_its_hash_and_never_the_secret():
    token = new_token()
    stored = hash_token(token)
    assert re.fullmatch(r"[0-9a-f]{64}", stored) and token not in stored
    assert stored == hash_token(token) != hash_token(token + "x")


def test_secrets_compare_without_exceptions_for_any_text():
    assert same("abc", "abc") and not same("abc", "abd") and not same("abc", "abcd")
    assert same("é", "é") and not same("", "x")


# -- origins ------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "url,origin",
    [
        ("https://App.Example.com:443/x?y=1#z", "https://app.example.com"),
        ("http://localhost:5173/a", "http://localhost:5173"),
        ("http://localhost:80", "http://localhost"),
        ("http://[::1]:8000/", "http://[::1]:8000"),
        ("  https://a.example.com  ", "https://a.example.com"),
    ],
)
def test_an_origin_is_written_the_way_a_browser_writes_it(url, origin):
    assert origin_of(url) == origin


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "ftp://example.com",
        "javascript:alert(1)",
        "//evil.example",
        "example.com",
        "http://user:pw@example.com",
        "http://example.com:99999",
        "http://",
        "data:text/html,x",
    ],
)
def test_things_that_are_not_plain_http_addresses_have_no_origin(bad):
    assert origin_of(bad) is None


def test_urls_in_the_settings_are_cleaned_and_checked():
    assert normalise_url(" https://studio.example.com/ ") == "https://studio.example.com"
    assert normalise_url("https://example.com/studio/") == "https://example.com/studio"
    for bad in (
        "localhost:8000",
        "https://example.com/?x=1",
        "https://example.com/#top",
        "ftp://x",
    ):
        with pytest.raises(ValueError, match="http"):
            normalise_url(bad)


def test_a_list_of_origins_is_cleaned_deduplicated_and_checked():
    text = "https://a.example.com, http://localhost:5173/ ,https://a.example.com,"
    assert normalise_origins(text) == "https://a.example.com,http://localhost:5173"
    assert normalise_origins("") == "" and normalise_origins(" , ") == ""
    with pytest.raises(ValueError, match="not an origin"):
        normalise_origins("https://a.example.com/path")
    with pytest.raises(ValueError, match="not an origin"):
        normalise_origins("nonsense")


def test_localhost_and_the_loopback_address_are_twins():
    assert loopback_aliases("http://localhost:5173") == ("http://127.0.0.1:5173",)
    assert loopback_aliases("http://127.0.0.1:8000") == ("http://localhost:8000",)
    assert loopback_aliases("https://example.com") == ()
    assert loopback_aliases("http://localhost") == ("http://127.0.0.1",)


# -- redirects ----------------------------------------------------------------------------
@pytest.mark.parametrize(
    "target,expected",
    [
        ("/notebooks/3", "http://localhost:5173/notebooks/3"),
        ("/", "http://localhost:5173/"),
        ("/a?b=c#d", "http://localhost:5173/a?b=c#d"),
        ("https://app.example.com/x?y=1", "https://app.example.com/x?y=1"),
        (FRONT, FRONT),
    ],
)
def test_safe_redirects_stay_on_trusted_sites(target, expected):
    assert safe_redirect(target, frontend_url=FRONT, origins=ORIGINS) == expected


@pytest.mark.parametrize(
    "target",
    [
        None,
        "",
        "notebooks",
        "https://evil.example/x",
        "//evil.example",
        "///evil.example",
        "/\\evil.example",
        "\\\\evil.example",
        "javascript:alert(1)",
        "data:text/html,x",
        "/a\nb",
        "/a\rb",
        "/a\x00b",
        "/\u00e9",
        "/" + "a" * 600,
        "https://app.example.com@evil.example/",
        "http://localhost:5173.evil.example/",
        "http://user:pw@localhost:5173/",
        "https://app.example.com:444/",
    ],
)
def test_everything_else_is_refused_not_followed(target):
    assert safe_redirect(target, frontend_url=FRONT, origins=ORIGINS) is None


def test_query_parameters_are_added_to_what_a_url_already_has():
    assert (
        with_query("http://localhost:5173", auth_error="denied")
        == "http://localhost:5173?auth_error=denied"
    )
    assert with_query("http://x.test/p?a=1", b="two words") == "http://x.test/p?a=1&b=two+words"


def test_the_addresses_providers_use_are_built_from_the_public_url():
    assert (
        callback_url("https://api.example.com", "github")
        == "https://api.example.com/api/auth/callback/github"
    )
    assert (
        login_url("http://localhost:8000", "google")
        == "http://localhost:8000/api/auth/login/google"
    )


# -- cookies ------------------------------------------------------------------------------
def test_a_cookie_spec_gives_the_arguments_for_setting_and_for_deleting():
    spec = CookieSpec("sid", "secret", 3600, "/", True, "lax")
    assert spec.set_kwargs() == {
        "key": "sid",
        "value": "secret",
        "max_age": 3600,
        "path": "/",
        "secure": True,
        "httponly": True,
        "samesite": "lax",
    }
    assert spec.delete_kwargs() == {
        "key": "sid",
        "path": "/",
        "secure": True,
        "httponly": True,
        "samesite": "lax",
    }
    gone = spec.expired()
    assert (gone.value, gone.max_age, gone.name, gone.path) == ("", 0, "sid", "/")


# -- the settings -------------------------------------------------------------------------
def config(**values):
    return AuthConfig(SimpleNamespace(**values) if values else None)


def test_the_defaults_are_the_cautious_ones():
    c = config()
    assert (c.mode, c.demo_enabled, c.cookie_samesite) == ("required", True, "lax")
    assert (c.public_url, c.frontend_url) == ("http://localhost:8000", "http://localhost:5173")
    assert (c.session_ttl, c.session_max_age, c.demo_ttl) == (604_800.0, 2_592_000.0, 86_400.0)
    assert (c.google_client_id, c.google_client_secret, c.github_client_id) == ("", "", "")
    assert c.secure is False and c.cookie_name == "nixstudio_session"


def test_the_keys_and_the_protocol_cannot_drift_apart():
    assert {ref.key for ref in AuthConfig.specs()} == set(protocol_members(AuthSettings))
    assert all(ref.doc and ref.key.startswith("auth_") for ref in AuthConfig.specs())
    assert len(AuthConfig.specs()) == 27


def test_trusted_origins_are_the_front_end_the_api_and_the_extras_with_their_loopback_twins():
    c = config(
        auth_frontend_url="https://app.example.com/",
        auth_public_url="https://api.example.com",
        auth_allowed_origins="https://other.example.com",
    )
    assert c.origins == (
        "https://app.example.com",
        "https://api.example.com",
        "https://other.example.com",
    )
    local = config().origins
    assert local == (
        "http://localhost:5173",
        "http://localhost:8000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:8000",
    )


@pytest.mark.parametrize(
    "values,secure",
    [
        ({"auth_public_url": "https://api.example.com"}, True),
        ({"auth_public_url": "http://localhost:8000"}, False),
        ({"auth_public_url": "https://x.test", "auth_cookie_secure": "never"}, False),
        ({"auth_public_url": "http://localhost:8000", "auth_cookie_secure": "always"}, True),
        ({"auth_public_url": "http://localhost:8000", "auth_cookie_samesite": "none"}, True),
    ],
)
def test_cookies_are_secure_when_the_api_is_https_or_when_told_to_be(values, secure):
    assert config(**values).secure is secure


@pytest.mark.parametrize(
    "key,bad",
    [
        ("auth_mode", "maybe"),
        ("auth_public_url", "localhost:8000"),
        ("auth_frontend_url", "ftp://x"),
        ("auth_allowed_origins", "https://a.example.com/path"),
        ("auth_cookie_name", "bad name"),
        ("auth_cookie_name", ""),
        ("auth_cookie_secure", "sometimes"),
        ("auth_cookie_samesite", "wild"),
        ("auth_session_ttl", 0),
        ("auth_max_sessions", 0),
        ("auth_demo_ttl", -1),
    ],
)
def test_bad_values_are_refused_by_the_casts(key, bad):
    attribute = key.removeprefix("auth_")
    attribute = {"allowed_origins": "allowed_origins"}.get(attribute, attribute)
    with pytest.raises(ValueError):
        getattr(AuthConfig(SimpleNamespace(**{key: bad})), attribute)


def test_values_are_read_live_and_secrets_have_no_default():
    source = SimpleNamespace(auth_google_client_id=" id ", auth_session_ttl="60")
    c = AuthConfig(source)
    assert c.google_client_id == "id" and c.session_ttl == 60.0
    source.auth_session_ttl = 120
    assert c.session_ttl == 120.0
    assert c.callback("google") == "http://localhost:8000/api/auth/callback/google"
    assert c.login("github") == "http://localhost:8000/api/auth/login/github"
