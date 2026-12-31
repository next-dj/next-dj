"""Per-connection limits of a WebSocket, its ping interval and its upstream frames."""

import math
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final, Self, TypeGuard

from django.core.exceptions import ImproperlyConfigured

from next.bridge.workers import default_size
from next.conf.merge import FROZEN_DEFAULTS
from next.conf.scopes import scope_setting, scope_value
from next.conf.shapes import int_between, positive_number
from next.ports import current_clock
from next.wire import MAX_PAUSE

from .frames import MAX_INBOUND_BYTES


_UPSTREAM: Final[Mapping[str, int | float]] = FROZEN_DEFAULTS["REALTIME"]["UPSTREAM"]
_TUNNEL: Final[Mapping[str, int | float]] = FROZEN_DEFAULTS["REALTIME"]["TUNNEL"]
_CONNECTIONS: Final[Mapping[str, int | float | None]] = FROZEN_DEFAULTS["REALTIME"][
    "CONNECTIONS"
]
UPSTREAM_KEYS: Final = frozenset(_UPSTREAM)
TUNNEL_KEYS: Final = frozenset(_TUNNEL)
HANDLER_POOL_KEYS: Final = frozenset(FROZEN_DEFAULTS["REALTIME"]["HANDLER_POOL"])
WORKER_POOL_KEYS: Final = frozenset(FROZEN_DEFAULTS["REALTIME"]["WORKER_POOL"])
CONNECTIONS_KEYS: Final = frozenset(_CONNECTIONS)
MAX_RATE: Final = 1000
MAX_BURST: Final = 1000
MAX_CONCURRENCY: Final = 64
MAX_TIMEOUT: Final = 600
MAX_REPLY_BYTES: Final = 64 * 1024 * 1024
MAX_POOL_SIZE: Final = 1024
MAX_CONNECTIONS: Final = 10_000_000
MAX_HANDSHAKE_RATE: Final = 100_000
CLOSE_TIMEOUT: Final = 5.0
"""The seconds a close waits for the threads and loops it stops, so none hangs it."""


def valid_heartbeat(value: object) -> TypeGuard[float]:
    """Whether a `HEARTBEAT` value is a positive finite number of seconds."""
    return positive_number(value, math.inf)


def heartbeat_seconds() -> float:
    """Return the WebSocket ping interval of `HEARTBEAT`, refusing a misfit one."""
    return float(
        scope_setting(
            "REALTIME",
            "HEARTBEAT",
            valid_heartbeat,
            "a positive finite number of seconds",
        )
    )


def valid_rate(value: object) -> bool:
    """Whether an `UPSTREAM['RATE']` value is a positive number of frames a second."""
    return positive_number(value, MAX_RATE)


def valid_burst(value: object) -> bool:
    """Whether an `UPSTREAM['BURST']` value is a positive whole number of frames."""
    return int_between(value, 1, MAX_BURST)


def valid_max_bytes(value: object) -> bool:
    """Whether an `UPSTREAM['MAX_BYTES']` value fits inside one inbound frame."""
    return int_between(value, 1, MAX_INBOUND_BYTES)


def valid_concurrency(value: object) -> bool:
    """Whether an `UPSTREAM` or `TUNNEL` `CONCURRENCY` is a positive count of tasks."""
    return int_between(value, 1, MAX_CONCURRENCY)


def valid_timeout(value: object) -> bool:
    """Whether an `UPSTREAM` or `TUNNEL` `TIMEOUT` is a positive number of seconds."""
    return positive_number(value, MAX_TIMEOUT)


def valid_reply_bytes(value: object) -> bool:
    """Whether a `TUNNEL['MAX_REPLY_BYTES']` value is a positive byte count."""
    return int_between(value, 1, MAX_REPLY_BYTES)


@dataclass(frozen=True, slots=True)
class UpstreamLimits:
    """The token bucket the frames of a connection share and the bounds of `up`."""

    rate: float
    burst: int
    max_bytes: int
    concurrency: int
    timeout: float

    @classmethod
    def configured(cls) -> Self:
        """Read `REALTIME['UPSTREAM']`, raising `ImproperlyConfigured` for a bad one."""
        raw = scope_value("REALTIME", "UPSTREAM")
        if not isinstance(raw, Mapping) or not set(raw) <= UPSTREAM_KEYS:
            msg = (
                "REALTIME.UPSTREAM must be a mapping of RATE, BURST, MAX_BYTES, "
                "CONCURRENCY and TIMEOUT."
            )
            raise ImproperlyConfigured(msg)
        rate = raw.get("RATE", _UPSTREAM["RATE"])
        burst = raw.get("BURST", _UPSTREAM["BURST"])
        max_bytes = raw.get("MAX_BYTES", _UPSTREAM["MAX_BYTES"])
        concurrency = raw.get("CONCURRENCY", _UPSTREAM["CONCURRENCY"])
        timeout = raw.get("TIMEOUT", _UPSTREAM["TIMEOUT"])
        if not (
            valid_rate(rate)
            and valid_burst(burst)
            and valid_max_bytes(max_bytes)
            and valid_concurrency(concurrency)
            and valid_timeout(timeout)
        ):
            msg = "REALTIME.UPSTREAM holds a value out of range."
            raise ImproperlyConfigured(msg)
        return cls(
            float(rate), int(burst), int(max_bytes), int(concurrency), float(timeout)
        )


@dataclass(frozen=True, slots=True)
class TunnelLimits:
    """How many tunneled requests a connection runs at once, for how long, how big."""

    concurrency: int
    timeout: float
    max_reply_bytes: int

    @classmethod
    def configured(cls) -> Self | None:
        """Read `REALTIME['TUNNEL']`, None when it is False and the tunnel is off."""
        raw = scope_value("REALTIME", "TUNNEL")
        if raw is False:
            return None
        if not isinstance(raw, Mapping) or not set(raw) <= TUNNEL_KEYS:
            msg = (
                "REALTIME.TUNNEL must be False or a mapping of CONCURRENCY, TIMEOUT "
                "and MAX_REPLY_BYTES."
            )
            raise ImproperlyConfigured(msg)
        concurrency = raw.get("CONCURRENCY", _TUNNEL["CONCURRENCY"])
        timeout = raw.get("TIMEOUT", _TUNNEL["TIMEOUT"])
        reply = raw.get("MAX_REPLY_BYTES", _TUNNEL["MAX_REPLY_BYTES"])
        if not (
            valid_concurrency(concurrency)
            and valid_timeout(timeout)
            and valid_reply_bytes(reply)
        ):
            msg = "REALTIME.TUNNEL holds a value out of range."
            raise ImproperlyConfigured(msg)
        return cls(int(concurrency), float(timeout), int(reply))


def valid_pool_size(value: object) -> TypeGuard[int | None]:
    """Whether a pool `SIZE` is None for the default or a thread count up to the cap."""
    return value is None or int_between(value, 1, MAX_POOL_SIZE)


def valid_connection_cap(value: object) -> TypeGuard[int | None]:
    """Whether `CONNECTIONS['MAX']` is None for no cap or a positive socket count."""
    return value is None or int_between(value, 1, MAX_CONNECTIONS)


def valid_handshake_rate(value: object) -> TypeGuard[float]:
    """Whether `CONNECTIONS['RATE']` is a positive number of handshakes a second."""
    return positive_number(value, MAX_HANDSHAKE_RATE)


def valid_handshake_burst(value: object) -> TypeGuard[int]:
    """Whether `CONNECTIONS['BURST']` is a positive whole number of handshakes."""
    return int_between(value, 1, MAX_HANDSHAKE_RATE)


def valid_reconnect(value: object) -> TypeGuard[float]:
    """Whether `CONNECTIONS['RECONNECT']` is a pause in seconds a client keeps to."""
    return positive_number(value, MAX_PAUSE)


def _section(key: str, keys: frozenset[str]) -> Mapping[str, object]:
    """Return a limits mapping of `REALTIME`, refusing one with an unknown key."""
    raw = scope_value("REALTIME", key)
    if not isinstance(raw, Mapping) or not set(raw) <= keys:
        msg = f"REALTIME.{key} must be a mapping of {', '.join(sorted(keys))}."
        raise ImproperlyConfigured(msg)
    return raw


@dataclass(frozen=True, slots=True)
class PoolLimits:
    """How many threads a pool runs and how many of them one connection may hold."""

    size: int
    share: int

    @classmethod
    def handlers(cls) -> Self:
        """Read `REALTIME['HANDLER_POOL']`, a quarter of the pool per connection."""
        raw = _section("HANDLER_POOL", HANDLER_POOL_KEYS)
        size, share = raw.get("SIZE"), raw.get("SHARE")
        if not valid_pool_size(size) or not valid_pool_size(share):
            msg = "REALTIME.HANDLER_POOL holds a value out of range."
            raise ImproperlyConfigured(msg)
        threads = default_size() if size is None else int(size)
        held = max(1, threads // 4) if share is None else min(int(share), threads)
        return cls(threads, held)

    @classmethod
    def workers(cls) -> Self:
        """Read `REALTIME['WORKER_POOL']`, whose threads no connection holds alone."""
        size = _section("WORKER_POOL", WORKER_POOL_KEYS).get("SIZE")
        if not valid_pool_size(size):
            msg = "REALTIME.WORKER_POOL holds a value out of range."
            raise ImproperlyConfigured(msg)
        threads = default_size() if size is None else int(size)
        return cls(threads, threads)


@dataclass(frozen=True, slots=True)
class ConnectionLimits:
    """The sockets one process serves at once, its handshake pace and reconnect spread.

    `reconnect` bounds the jittered delay a client waits after a refusal or a shutdown.
    """

    cap: int | None
    rate: float
    burst: int
    reconnect: float

    @classmethod
    def configured(cls) -> Self:
        """Read `REALTIME['CONNECTIONS']`, raising `ImproperlyConfigured` if misfit."""
        raw = _section("CONNECTIONS", CONNECTIONS_KEYS)
        cap = raw.get("MAX", _CONNECTIONS["MAX"])
        rate = raw.get("RATE", _CONNECTIONS["RATE"])
        burst = raw.get("BURST", _CONNECTIONS["BURST"])
        reconnect = raw.get("RECONNECT", _CONNECTIONS["RECONNECT"])
        if not (
            valid_connection_cap(cap)
            and valid_handshake_rate(rate)
            and valid_handshake_burst(burst)
            and valid_reconnect(reconnect)
        ):
            msg = "REALTIME.CONNECTIONS holds a value out of range."
            raise ImproperlyConfigured(msg)
        return cls(
            None if cap is None else int(cap), float(rate), int(burst), float(reconnect)
        )

    @property
    def pause(self) -> int:
        """Return `reconnect` in milliseconds, which a client draws its return under."""
        return max(1, int(self.reconnect * 1000))

    def delay(self) -> int:
        """Return random milliseconds up to `pause`, so a crowd sent away parts."""
        return 1 + secrets.randbelow(self.pause)


@dataclass(frozen=True, slots=True)
class SocketLimits:
    """The upstream and tunnel limits of a connection, None for a disabled tunnel.

    `connections` tells its client how long to stay away once the server ends it.
    """

    upstream: UpstreamLimits
    tunnel: TunnelLimits | None
    connections: ConnectionLimits = field(default_factory=ConnectionLimits.configured)

    @classmethod
    def configured(cls) -> Self:
        """Read the settings, raising `ImproperlyConfigured` for a bad one."""
        return cls(UpstreamLimits.configured(), TunnelLimits.configured())


class TokenBucket:
    """Admit frames at a steady rate with room for a burst."""

    __slots__ = ("_burst", "_rate", "_since", "_tokens")

    def __init__(self, rate: float, burst: int) -> None:
        """Start full, so a fresh connection may spend its whole burst at once."""
        self._rate = rate
        self._burst = float(burst)
        self._tokens = float(burst)
        self._since = current_clock().now()

    def take(self) -> bool:
        """Spend one token, False when the bucket is empty and the frame is refused.

        A clock bound since may stand behind the last instant, which takes no token.
        """
        now = current_clock().now()
        earned = max(0.0, now - self._since) * self._rate
        self._tokens = min(self._burst, self._tokens + earned)
        self._since = now
        if self._tokens < 1:
            return False
        self._tokens -= 1
        return True


__all__ = [
    "CLOSE_TIMEOUT",
    "CONNECTIONS_KEYS",
    "HANDLER_POOL_KEYS",
    "MAX_BURST",
    "MAX_CONCURRENCY",
    "MAX_CONNECTIONS",
    "MAX_HANDSHAKE_RATE",
    "MAX_POOL_SIZE",
    "MAX_RATE",
    "MAX_REPLY_BYTES",
    "MAX_TIMEOUT",
    "TUNNEL_KEYS",
    "UPSTREAM_KEYS",
    "WORKER_POOL_KEYS",
    "ConnectionLimits",
    "PoolLimits",
    "SocketLimits",
    "TokenBucket",
    "TunnelLimits",
    "UpstreamLimits",
    "heartbeat_seconds",
    "valid_burst",
    "valid_concurrency",
    "valid_connection_cap",
    "valid_handshake_burst",
    "valid_handshake_rate",
    "valid_heartbeat",
    "valid_max_bytes",
    "valid_pool_size",
    "valid_rate",
    "valid_reconnect",
    "valid_reply_bytes",
    "valid_timeout",
]
