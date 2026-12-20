"""Sign in with GitHub (OAuth app, authorization code flow with PKCE).

GitHub's token endpoint answers 200 even for a bad code, with the reason in the body, and its
API wants a User-Agent. The person's email comes from the emails endpoint and only if GitHub
has verified it; a person with no (visible) verified email still signs in, just without one.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from nixstudio.auth.errors import ProviderError
from nixstudio.auth.models import HttpReply, ProviderIdentity
from nixstudio.auth.properties import AuthConfig
from nixstudio.auth.protocols import OAuthHttp
from nixstudio.auth.providers.base import (
    access_token,
    bearer,
    build_url,
    https_url,
    text_of,
)

URLS = {
    "authorize": "https://github.com/login/oauth/authorize",
    "token": "https://github.com/login/oauth/access_token",
    "user": "https://api.github.com/user",
    "emails": "https://api.github.com/user/emails",
}


class GitHubProvider:
    name = "github"
    label = "GitHub"

    def __init__(
        self, client_id: str, client_secret: str, *, urls: Mapping[str, str] | None = None
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._urls = {**URLS, **(urls or {})}

    @classmethod
    def from_config(cls, config: AuthConfig) -> GitHubProvider | None:
        if config.github_client_id and config.github_client_secret:
            return cls(config.github_client_id, config.github_client_secret)
        return None

    def authorize_url(self, *, redirect_uri: str, state: str, challenge: str) -> str:
        return build_url(
            self._urls["authorize"],
            {
                "client_id": self._client_id,
                "redirect_uri": redirect_uri,
                "scope": "read:user user:email",
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "allow_signup": "true",
            },
        )

    async def identity(
        self, http: OAuthHttp, *, code: str, verifier: str, redirect_uri: str
    ) -> ProviderIdentity:
        reply = await http.post_form(
            self._urls["token"],
            {
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": redirect_uri,
            },
            {"Accept": "application/json"},
        )
        headers = {
            **bearer(access_token(reply, self.label)),
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "nixstudio",
        }
        profile = await http.get(self._urls["user"], headers)
        data = profile.data
        if profile.status != 200 or not isinstance(data, dict):
            raise ProviderError("GitHub did not say who signed in")
        number = data.get("id")
        if isinstance(number, bool) or not isinstance(number, int):
            raise ProviderError("GitHub did not say who signed in")
        email = _verified_email(await http.get(self._urls["emails"], headers))
        name = text_of(data.get("name")) or text_of(data.get("login")) or "GitHub user"
        return ProviderIdentity(str(number), name, email, https_url(data.get("avatar_url")))


def _verified_email(reply: HttpReply) -> str | None:
    """The primary verified address, else any verified one. A refused or odd answer (the
    scope was not granted, say) means no email, not a failed sign-in."""
    if reply.status != 200 or not isinstance(reply.data, list):
        return None
    entries: list[dict[str, Any]] = [
        item for item in reply.data if isinstance(item, dict) and item.get("verified") is True
    ]
    for preferred in (True, False):
        for item in entries:
            address = text_of(item.get("email"))
            if address is not None and (item.get("primary") is True) == preferred:
                return address
    return None
