"""The real HTTP client for finishing a sign-in: ``httpx`` (a dependency of the project)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from nixstudio.auth.errors import AuthUnavailableError, ProviderError
from nixstudio.auth.models import HttpReply


class HttpxOAuthHttp:
    """Implements ``OAuthHttp``. ``httpx`` is imported when a call is made, so the rest of the
    module works (and is testable) without it. Redirects are not followed and the timeout is
    read on every call, so changing it in the settings applies at once."""

    def __init__(self, timeout: Callable[[], float] = lambda: 10.0) -> None:
        self._timeout = timeout

    async def post_form(
        self, url: str, data: Mapping[str, str], headers: Mapping[str, str] | None = None
    ) -> HttpReply:
        return await self._send("POST", url, data=dict(data), headers=dict(headers or {}))

    async def get(self, url: str, headers: Mapping[str, str] | None = None) -> HttpReply:
        return await self._send("GET", url, headers=dict(headers or {}))

    async def _send(self, method: str, url: str, **options: Any) -> HttpReply:
        try:
            import httpx
        except ImportError as exc:
            raise AuthUnavailableError("the 'httpx' package is not installed") from exc
        try:
            async with httpx.AsyncClient(timeout=self._timeout(), follow_redirects=False) as client:
                response = await client.request(method, url, **options)
        except httpx.HTTPError as exc:
            host = urlsplit(url).hostname or "the provider"
            raise ProviderError(f"could not reach {host}") from exc
        try:
            body: Any = response.json()
        except ValueError:
            body = None
        return HttpReply(response.status_code, body)
