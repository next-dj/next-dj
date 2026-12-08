"""Resolve the realtime transports available to the current Django deployment."""

import logging
import threading
from collections.abc import Sequence
from typing import Final, TypeGuard

from next.caches import FRAMEWORK, memo
from next.conf.scopes import scope_setting


logger = logging.getLogger(__name__)

_websocket_mounted = threading.Event()
_unmounted_warned = threading.Event()
_warning_lock = threading.Lock()
_TRANSPORTS: Final = frozenset({"sse", "ws"})


def valid_transports(value: object) -> TypeGuard[Sequence[str] | None]:
    """Whether a `TRANSPORTS` value is None or a list of unique `sse` and `ws` names."""
    if value is None:
        return True
    return (
        isinstance(value, list | tuple)
        and bool(value)
        and all(isinstance(item, str) and item in _TRANSPORTS for item in value)
        and len(set(value)) == len(value)
    )


@memo(FRAMEWORK)
def active_transports() -> tuple[str, ...]:
    """Return enabled transports in preference order, always retaining SSE fallback.

    Without an explicit `TRANSPORTS` list, `ws` follows a WebSocket app mounted here.
    """
    selected = scope_setting(
        "REALTIME",
        "TRANSPORTS",
        valid_transports,
        "None or a unique non-empty list of only 'sse' and 'ws'",
    )
    if selected is None:
        return ("ws", "sse") if _websocket_mounted.is_set() else ("sse",)
    return ("ws", "sse") if "ws" in selected else ("sse",)


def warn_unmounted_websocket() -> None:
    """Log once per process that `ws` is offered while no WebSocket app is mounted.

    Only an explicit `TRANSPORTS` gets here, so every page tries a socket bound to fail.
    """
    if _websocket_mounted.is_set():
        return
    with _warning_lock:
        if _unmounted_warned.is_set():
            return
        _unmounted_warned.set()
    logger.warning(
        "REALTIME['TRANSPORTS'] lists 'ws' but this process mounts no WebSocket, "
        "so every page tries a socket that fails before it falls back to SSE. "
        "Serve next.realtime.application() or drop 'ws' from TRANSPORTS."
    )


def announce_websocket() -> None:
    """Record that this process serves the realtime WebSocket endpoint."""
    _websocket_mounted.set()
    active_transports.cache_clear()


def withdraw_websocket() -> bool:
    """Forget an announced WebSocket endpoint and report whether one was announced.

    Tests that start an ASGI server in process use it to hand the flag back.
    """
    announced = _websocket_mounted.is_set()
    _websocket_mounted.clear()
    active_transports.cache_clear()
    return announced


__all__ = [
    "active_transports",
    "announce_websocket",
    "valid_transports",
    "warn_unmounted_websocket",
    "withdraw_websocket",
]
