"""Exceptions of the redis extension."""

from __future__ import annotations


class RedisExtensionError(Exception):
    """Base class of every error raised by ``arche.ext.redis`` itself."""


class RedisNotStartedError(RedisExtensionError):
    """The client is used before the extension started (or after it stopped)."""


class RedisConnectionError(RedisExtensionError):
    """Redis could not be reached. Messages never contain the URL's password."""


class RedisUnavailableError(RedisExtensionError):
    """The ``redis`` package is not installed."""
