"""The ways of signing in. Each is an ``OAuthProvider``; ``builtin_providers`` lists them."""

from nixstudio.auth.protocols import ProviderFactory
from nixstudio.auth.providers.github import GitHubProvider
from nixstudio.auth.providers.google import GoogleProvider


def builtin_providers() -> dict[str, ProviderFactory]:
    """Provider id -> how to build it from the settings (None while it is not configured)."""
    return {"google": GoogleProvider.from_config, "github": GitHubProvider.from_config}


__all__ = ["GitHubProvider", "GoogleProvider", "builtin_providers"]
