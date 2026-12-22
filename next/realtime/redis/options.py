"""The options of the Redis broker, one schema for its constructor and its checks."""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final, Self, TypeGuard
from urllib.parse import urlsplit

from next.conf.shapes import Shape, count, non_negative_number, pick, text
from next.realtime.backends import QUEUE_OPTIONS, QUEUE_REPORTS, Reports
from next.realtime.codes import (
    E_REALTIME_REDIS_CLIENT_INVALID,
    E_REALTIME_REDIS_HEALTH_INTERVAL_INVALID,
    E_REALTIME_REDIS_PREFIX_INVALID,
    E_REALTIME_REDIS_SUBSCRIBE_MAX_INVALID,
    E_REALTIME_REDIS_URL_INVALID,
)


_BRACES = frozenset("{}")
_SCHEMES: Final = ("redis://", "rediss://", "unix://")


def _url(value: object) -> TypeGuard[str]:
    """Whether a `URL` has a scheme redis-py opens and a port a server can listen on."""
    if not text(value) or not value.lower().startswith(_SCHEMES):
        return False
    try:
        return urlsplit(value).port != 0
    except ValueError:
        return False


def _prefix(value: object) -> TypeGuard[str]:
    """Whether a `PREFIX` has a non-colon character and no brace that moves the tag."""
    return text(value) and bool(value.rstrip(":")) and _BRACES.isdisjoint(value)


def _interval(value: object) -> TypeGuard[float]:
    """Whether a `HEALTH_CHECK_INTERVAL` is a finite number of seconds from zero."""
    return non_negative_number(value, math.inf)


def _client(value: object) -> TypeGuard[Mapping[str, object]]:
    """Whether `CLIENT` is a mapping of keyword names that keeps decoded replies."""
    return (
        isinstance(value, Mapping)
        and all(isinstance(key, str) for key in value)
        and value.get("decode_responses", True) is True
    )


_DEFAULTS: Final[Mapping[str, Any]] = MappingProxyType(
    {
        "URL": "redis://localhost:6379/0",
        "PREFIX": "next",
        "HEALTH_CHECK_INTERVAL": 10.0,
        "CLIENT": MappingProxyType({}),
    }
)
OPTIONS: Final = QUEUE_OPTIONS | {
    "URL": Shape(
        _url, "a redis://, rediss:// or unix:// URL with a valid port", secret=True
    ),
    "PREFIX": Shape(_prefix, "a string with a non-colon character and no { or }"),
    "HEALTH_CHECK_INTERVAL": Shape(_interval, "a non-negative number of seconds"),
    "CLIENT": Shape(
        _client,
        "a mapping of keyword names that keeps decode_responses on",
        secret=True,
    ),
    "SUBSCRIBE_MAX_CONNECTIONS": Shape(count(1), "a positive integer"),
}
REPORTS: Final[Reports] = MappingProxyType(
    {
        **QUEUE_REPORTS,
        "URL": (
            E_REALTIME_REDIS_URL_INVALID,
            "Percent-encode a /, a # or a ? of the password.",
        ),
        "PREFIX": (
            E_REALTIME_REDIS_PREFIX_INVALID,
            "A brace moves the Redis Cluster hash tag off the topic name.",
        ),
        "HEALTH_CHECK_INTERVAL": (E_REALTIME_REDIS_HEALTH_INTERVAL_INVALID, None),
        "CLIENT": (E_REALTIME_REDIS_CLIENT_INVALID, None),
        "SUBSCRIBE_MAX_CONNECTIONS": (
            E_REALTIME_REDIS_SUBSCRIBE_MAX_INVALID,
            "It caps the Redis connections open streams hold at once.",
        ),
    }
)


@dataclass(frozen=True, slots=True)
class RedisOptions:
    """The options a broker runs on, the keywords of both its pools among them."""

    url: str
    prefix: str
    commands: Mapping[str, object]
    streams: Mapping[str, object]

    @classmethod
    def read(cls, options: Mapping[str, object]) -> Self:
        """Read `options` over the defaults, their shapes enforced by the broker.

        A subclass may widen `URL` and `PREFIX`, so here either is any string.
        """
        commands: dict[str, object] = {
            "health_check_interval": pick(
                options, "HEALTH_CHECK_INTERVAL", _interval, _DEFAULTS
            ),
            "socket_keepalive": True,
            **pick(options, "CLIENT", _client, _DEFAULTS),
            "decode_responses": True,
        }
        streams = dict(commands)
        if "SUBSCRIBE_MAX_CONNECTIONS" in options:
            streams["max_connections"] = options["SUBSCRIBE_MAX_CONNECTIONS"]
        return cls(
            pick(options, "URL", text, _DEFAULTS),
            pick(options, "PREFIX", text, _DEFAULTS).rstrip(":"),
            commands,
            streams,
        )


__all__ = ["OPTIONS", "REPORTS", "RedisOptions"]
