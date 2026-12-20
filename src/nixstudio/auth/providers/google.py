"""Sign in with Google (OpenID Connect, authorization code flow with PKCE).

The token comes straight from Google's token endpoint over TLS, so the person's details are
read from Google's userinfo endpoint with it rather than by checking an ID token's signature.
"""

from __future__ import annotations

from collections.abc import Mapping

from nixstudio.auth.errors import ProviderError
from nixstudio.auth.models import ProviderIdentity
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
    "authorize": "https://accounts.google.com/o/oauth2/v2/auth",
    "token": "https://oauth2.googleapis.com/token",
    "userinfo": "https://openidconnect.googleapis.com/v1/userinfo",
}


class GoogleProvider:
    name = "google"
    label = "Google"

    def __init__(
        self, client_id: str, client_secret: str, *, urls: Mapping[str, str] | None = None
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._urls = {**URLS, **(urls or {})}

    @classmethod
    def from_config(cls, config: AuthConfig) -> GoogleProvider | None:
        if config.google_client_id and config.google_client_secret:
            return cls(config.google_client_id, config.google_client_secret)
        return None

    def authorize_url(self, *, redirect_uri: str, state: str, challenge: str) -> str:
        return build_url(
            self._urls["authorize"],
            {
                "client_id": self._client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "prompt": "select_account",
            },
        )

    async def identity(
        self, http: OAuthHttp, *, code: str, verifier: str, redirect_uri: str
    ) -> ProviderIdentity:
        reply = await http.post_form(
            self._urls["token"],
            {
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": redirect_uri,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            },
        )
        token = access_token(reply, self.label)
        info = await http.get(self._urls["userinfo"], bearer(token))
        data = info.data
        if info.status != 200 or not isinstance(data, dict):
            raise ProviderError("Google did not say who signed in")
        subject = text_of(data.get("sub"))
        if subject is None:
            raise ProviderError("Google did not say who signed in")
        email = text_of(data.get("email")) if data.get("email_verified") is True else None
        name = text_of(data.get("name")) or (email.split("@")[0] if email else "Google user")
        return ProviderIdentity(subject, name, email, https_url(data.get("picture")))
