"""Google and GitHub, against a scripted HTTP client; and the real httpx adapter, against a
stand-in httpx."""

import asyncio
import sys
import types
from urllib.parse import parse_qs, urlsplit

import pytest
from auth_fakes import FakeHttp

from nixstudio.auth import (
    AuthConfig,
    AuthUnavailableError,
    GitHubProvider,
    GoogleProvider,
    HttpReply,
    OAuthProvider,
    ProviderError,
    builtin_providers,
)
from nixstudio.auth.adapters.httpx_client import HttpxOAuthHttp
from nixstudio.auth.providers import github as github_urls
from nixstudio.auth.providers import google as google_urls

G_TOKEN, G_INFO = google_urls.URLS["token"], google_urls.URLS["userinfo"]
H_TOKEN, H_USER, H_MAIL = (
    github_urls.URLS["token"],
    github_urls.URLS["user"],
    github_urls.URLS["emails"],
)
CALLBACK = "http://localhost:8000/api/auth/callback/google"


def run(coro):
    return asyncio.run(coro)


def query_of(url):
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def google(replies):
    return GoogleProvider("cid", "csecret"), FakeHttp(replies)


def identify(provider, http, code="the-code"):
    return run(provider.identity(http, code=code, verifier="the-verifier", redirect_uri=CALLBACK))


# -- Google -------------------------------------------------------------------------------
def test_the_google_address_carries_everything_the_flow_needs():
    url = GoogleProvider("cid", "csecret").authorize_url(
        redirect_uri=CALLBACK, state="S", challenge="C"
    )
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert query_of(url) == {
        "client_id": "cid",
        "redirect_uri": CALLBACK,
        "response_type": "code",
        "scope": "openid email profile",
        "state": "S",
        "code_challenge": "C",
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    assert "csecret" not in url


def test_google_trades_the_code_for_the_persons_details():
    provider, http = google(
        {
            ("POST", G_TOKEN): HttpReply(200, {"access_token": "tok", "id_token": "ignored"}),
            ("GET", G_INFO): HttpReply(
                200,
                {
                    "sub": "1234",
                    "name": "Ada",
                    "email": "ada@example.org",
                    "email_verified": True,
                    "picture": "https://img.example/a.png",
                },
            ),
        }
    )
    who = identify(provider, http)
    assert (who.subject, who.name, who.email, who.avatar_url) == (
        "1234",
        "Ada",
        "ada@example.org",
        "https://img.example/a.png",
    )
    token_call, info_call = http.calls
    assert token_call["data"] == {
        "grant_type": "authorization_code",
        "code": "the-code",
        "code_verifier": "the-verifier",
        "redirect_uri": CALLBACK,
        "client_id": "cid",
        "client_secret": "csecret",
    }
    assert info_call["headers"] == {"Authorization": "Bearer tok"}


def test_an_email_google_does_not_vouch_for_is_not_kept_and_names_fall_back():
    base = {"sub": "1", "email": "ada@example.org", "picture": "http://insecure.example/a.png"}
    for info, name, email, avatar in (
        ({**base, "email_verified": False}, "Google user", None, None),
        ({**base, "email_verified": "true"}, "Google user", None, None),
        ({**base, "email_verified": True}, "ada", "ada@example.org", None),
        ({**base, "email_verified": True, "name": "  "}, "ada", "ada@example.org", None),
    ):
        provider, http = google(
            {
                ("POST", G_TOKEN): HttpReply(200, {"access_token": "t"}),
                ("GET", G_INFO): HttpReply(200, info),
            }
        )
        who = identify(provider, http)
        assert (who.name, who.email, who.avatar_url) == (name, email, avatar)


@pytest.mark.parametrize(
    "token_reply",
    [
        HttpReply(400, {"error": "invalid_grant", "error_description": "Bad Request details"}),
        HttpReply(200, {}),
        HttpReply(200, None),
        HttpReply(200, {"access_token": ""}),
        HttpReply(200, ["not", "a", "dict"]),
        HttpReply(500, None),
    ],
)
def test_a_token_google_will_not_give_is_a_provider_error_without_the_providers_prose(token_reply):
    provider, http = google({("POST", G_TOKEN): token_reply})
    with pytest.raises(ProviderError, match="Google did not accept") as info:
        identify(provider, http)
    assert "Bad Request details" not in str(info.value)
    assert len(http.calls) == 1  # no point asking who it is without a token


def test_the_error_code_google_gave_is_named_but_cut_short():
    provider, http = google({("POST", G_TOKEN): HttpReply(400, {"error": "x" * 500})})
    with pytest.raises(ProviderError) as info:
        identify(provider, http)
    assert len(str(info.value)) < 120


@pytest.mark.parametrize(
    "info",
    [
        HttpReply(401, {"error": "invalid_token"}),
        HttpReply(200, None),
        HttpReply(200, {}),
        HttpReply(200, {"sub": ""}),
        HttpReply(200, {"sub": 12345}),
        HttpReply(200, ["x"]),
    ],
)
def test_an_answer_without_who_it_is_fails_the_sign_in(info):
    provider, http = google(
        {("POST", G_TOKEN): HttpReply(200, {"access_token": "t"}), ("GET", G_INFO): info}
    )
    with pytest.raises(ProviderError, match="did not say who"):
        identify(provider, http)


def test_a_network_failure_is_passed_on_as_the_providers_error():
    provider, http = google(
        {("POST", G_TOKEN): ProviderError("could not reach oauth2.googleapis.com")}
    )
    with pytest.raises(ProviderError, match="could not reach"):
        identify(provider, http)


def test_google_is_on_only_when_both_halves_of_its_credentials_are_set():
    def made(**values):
        return GoogleProvider.from_config(AuthConfig(type("S", (), values)()))

    assert made(auth_google_client_id="id", auth_google_client_secret="secret") is not None
    assert made(auth_google_client_id="id") is None
    assert made(auth_google_client_secret="secret") is None
    assert made() is None


# -- GitHub -------------------------------------------------------------------------------
def github(replies):
    return GitHubProvider("hid", "hsecret"), FakeHttp(replies)


def hub_ok(profile, emails):
    return {
        ("POST", H_TOKEN): HttpReply(200, {"access_token": "gho", "token_type": "bearer"}),
        ("GET", H_USER): HttpReply(200, profile),
        ("GET", H_MAIL): emails,
    }


def test_the_github_address_carries_everything_the_flow_needs():
    url = GitHubProvider("hid", "hsecret").authorize_url(
        redirect_uri=CALLBACK, state="S", challenge="C"
    )
    assert url.startswith("https://github.com/login/oauth/authorize?")
    assert query_of(url) == {
        "client_id": "hid",
        "redirect_uri": CALLBACK,
        "scope": "read:user user:email",
        "state": "S",
        "code_challenge": "C",
        "code_challenge_method": "S256",
        "allow_signup": "true",
    }


def test_github_trades_the_code_for_the_persons_details():
    provider, http = github(
        hub_ok(
            {
                "id": 583231,
                "login": "octocat",
                "name": "The Octocat",
                "avatar_url": "https://avatars.example/o.png",
            },
            HttpReply(200, [{"email": "o@example.org", "primary": True, "verified": True}]),
        )
    )
    who = identify(provider, http)
    assert (who.subject, who.name, who.email, who.avatar_url) == (
        "583231",
        "The Octocat",
        "o@example.org",
        "https://avatars.example/o.png",
    )
    token_call, user_call, mail_call = http.calls
    assert token_call["headers"] == {"Accept": "application/json"}
    assert (
        token_call["data"]["code_verifier"] == "the-verifier"
        and token_call["data"]["client_secret"] == "hsecret"
    )
    assert (
        user_call["headers"]["Authorization"] == "Bearer gho"
        and user_call["headers"]["User-Agent"] == "nixstudio"
    )
    assert mail_call["headers"] == user_call["headers"]


def test_the_email_is_the_primary_verified_one_else_any_verified_one_else_none():
    entries = [
        {"email": "unverified@example.org", "primary": True, "verified": False},
        {"email": "other@example.org", "primary": False, "verified": True},
        {"email": "main@example.org", "primary": True, "verified": True},
    ]
    for emails, expected in (
        (entries, "main@example.org"),
        (entries[:2], "other@example.org"),
        (entries[:1], None),
        ([], None),
        ([{"email": "  ", "primary": True, "verified": True}, "junk", 5], None),
    ):
        provider, http = github(hub_ok({"id": 1, "login": "x"}, HttpReply(200, emails)))
        assert identify(provider, http).email == expected


@pytest.mark.parametrize(
    "mail",
    [
        HttpReply(403, {"message": "Resource not accessible"}),
        HttpReply(200, None),
        HttpReply(200, {"not": "a list"}),
    ],
)
def test_a_missing_email_scope_means_no_email_not_a_failed_sign_in(mail):
    provider, http = github(hub_ok({"id": 7, "login": "octo"}, mail))
    who = identify(provider, http)
    assert (who.subject, who.name, who.email) == ("7", "octo", None)


def test_the_name_falls_back_to_the_login_and_then_to_a_placeholder():
    for profile, name in (
        ({"id": 1, "login": "octo", "name": None}, "octo"),
        ({"id": 1}, "GitHub user"),
    ):
        provider, http = github(hub_ok(profile, HttpReply(200, [])))
        assert identify(provider, http).name == name


def test_github_says_a_bad_code_is_bad_with_a_200_and_that_is_still_a_failure():
    provider, http = github(
        {
            ("POST", H_TOKEN): HttpReply(
                200,
                {
                    "error": "bad_verification_code",
                    "error_description": "The code passed is incorrect",
                },
            )
        }
    )
    with pytest.raises(ProviderError, match="bad_verification_code") as info:
        identify(provider, http)
    assert "incorrect" not in str(info.value)


@pytest.mark.parametrize(
    "profile",
    [
        HttpReply(401, {"message": "Bad credentials"}),
        HttpReply(200, None),
        HttpReply(200, {"login": "no id"}),
        HttpReply(200, {"id": True}),
        HttpReply(200, {"id": "12"}),
    ],
)
def test_a_profile_without_a_numeric_id_fails_the_sign_in(profile):
    provider, http = github(
        {("POST", H_TOKEN): HttpReply(200, {"access_token": "t"}), ("GET", H_USER): profile}
    )
    with pytest.raises(ProviderError, match="did not say who"):
        identify(provider, http)


def test_github_is_on_only_when_both_halves_of_its_credentials_are_set():
    def made(**values):
        return GitHubProvider.from_config(AuthConfig(type("S", (), values)()))

    assert made(auth_github_client_id="id", auth_github_client_secret="s") is not None
    assert made(auth_github_client_id="id") is None and made() is None


def test_the_builtin_providers_are_google_and_github_and_satisfy_the_port():
    factories = builtin_providers()
    assert list(factories) == ["google", "github"]
    configured = AuthConfig(
        type(
            "S",
            (),
            {
                "auth_google_client_id": "a",
                "auth_google_client_secret": "b",
                "auth_github_client_id": "c",
                "auth_github_client_secret": "d",
            },
        )()
    )
    for name, factory in factories.items():
        provider = factory(configured)
        assert isinstance(provider, OAuthProvider) and provider.name == name
        assert factory(AuthConfig(None)) is None


# -- the real HTTP client, against a stand-in for httpx ------------------------------------
class FakeResponse:
    def __init__(self, status, body, bad_json=False):
        self.status_code, self._body, self._bad = status, body, bad_json

    def json(self):
        if self._bad:
            raise ValueError("not json")
        return self._body


def fake_httpx(response=None, error=None):
    log = []

    class HTTPError(Exception):
        pass

    class AsyncClient:
        def __init__(self, timeout, follow_redirects):
            log.append({"timeout": timeout, "follow_redirects": follow_redirects})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def request(self, method, url, **options):
            log.append({"method": method, "url": url, **options})
            if error is not None:
                raise HTTPError(error)
            return response

    module = types.ModuleType("httpx")
    module.AsyncClient, module.HTTPError = AsyncClient, HTTPError
    return module, log


def test_the_real_client_posts_a_form_and_reads_the_json(monkeypatch):
    module, log = fake_httpx(FakeResponse(200, {"access_token": "t"}))
    monkeypatch.setitem(sys.modules, "httpx", module)
    client = HttpxOAuthHttp(lambda: 3.5)
    reply = run(
        client.post_form("https://idp.example/token", {"a": "b"}, {"Accept": "application/json"})
    )
    assert reply == HttpReply(200, {"access_token": "t"})
    assert log[0] == {"timeout": 3.5, "follow_redirects": False}  # never follows a redirect
    assert log[1] == {
        "method": "POST",
        "url": "https://idp.example/token",
        "data": {"a": "b"},
        "headers": {"Accept": "application/json"},
    }


def test_the_real_client_gets_and_tolerates_a_body_that_is_not_json(monkeypatch):
    module, log = fake_httpx(FakeResponse(502, None, bad_json=True))
    monkeypatch.setitem(sys.modules, "httpx", module)
    reply = run(HttpxOAuthHttp().get("https://idp.example/me"))
    assert reply == HttpReply(502, None)
    assert log[1] == {"method": "GET", "url": "https://idp.example/me", "headers": {}}


def test_a_network_failure_names_the_host_but_nothing_else(monkeypatch):
    module, _ = fake_httpx(error="connection refused to https://idp.example/token?code=SECRET")
    monkeypatch.setitem(sys.modules, "httpx", module)
    with pytest.raises(ProviderError) as info:
        run(HttpxOAuthHttp().post_form("https://idp.example/token?code=SECRET", {"code": "SECRET"}))
    assert str(info.value) == "could not reach idp.example"


def test_a_missing_httpx_package_is_an_unavailable_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "httpx", None)
    with pytest.raises(AuthUnavailableError, match="httpx"):
        run(HttpxOAuthHttp().get("https://idp.example/"))
