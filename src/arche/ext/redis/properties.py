"""The reserved settings of the redis extension.

Same contract as every module's config: ``RedisConfig(None)`` gives the defaults and
``RedisConfig(any_object)`` reads matching ``redis_*`` attributes live.
"""

from __future__ import annotations

from arche.core import SettingRef, SettingsView
from arche.core.casts import non_negative_float, positive_int, to_bool


def _url(value: object) -> str:
    text = str(value).strip()
    if "://" not in text:
        raise ValueError("must be a URL such as redis://host:6379/0")
    return text


class RedisConfig(SettingsView):
    url = SettingRef(
        "redis_url",
        "redis://localhost:6379/0",
        _url,
        "Connection URL (a password in it is hidden in logs).",
    )
    max_connections = SettingRef(
        "redis_max_connections", 10, positive_int, "Connections kept in the client's pool."
    )
    connect_timeout = SettingRef(
        "redis_connect_timeout",
        5.0,
        non_negative_float,
        "Seconds to wait when connecting (0 = no limit).",
    )
    socket_timeout = SettingRef(
        "redis_socket_timeout",
        5.0,
        non_negative_float,
        "Seconds to wait for a reply (0 = no limit).",
    )
    decode_responses = SettingRef(
        "redis_decode_responses", True, to_bool, "Return str instead of bytes."
    )
    health_interval = SettingRef(
        "redis_health_interval",
        15.0,
        non_negative_float,
        "Seconds between background pings (0 = off).",
    )
    required = SettingRef(
        "redis_required",
        True,
        to_bool,
        "Fail start-up when redis is unreachable; if false, start and keep retrying.",
    )
    reconnect_on_change = SettingRef(
        "redis_reconnect_on_change",
        True,
        to_bool,
        "Rebuild the client when its connection settings change.",
    )
