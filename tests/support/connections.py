import threading
from typing import TYPE_CHECKING

import pytest

from next import connections as thread_connections


if TYPE_CHECKING:
    from collections.abc import Callable


class Connection:
    """Stand-in for a Django connection, recording its checks and its close."""

    def __init__(self, alias: str = "default", error: Exception | None = None) -> None:
        """Open a connection on `alias`, outside any transaction, failing if told to."""
        self.alias = alias
        self.error = error
        self.connection: object | None = object()
        self.in_atomic_block = False
        self.refreshed = 0
        self.closed = threading.Event()
        self.closed_on: threading.Thread | None = None
        self.execute_wrappers: list[Callable[..., object]] = []

    def close_if_unusable_or_obsolete(self) -> None:
        self.refreshed += 1
        if self.error is not None:
            raise self.error

    def close(self) -> None:
        self.connection = None
        self.closed_on = threading.current_thread()
        self.closed.set()
        if self.error is not None:
            raise self.error


class Connections:
    """Stand-in for `django.db.connections`, holding connections per thread."""

    def __init__(self) -> None:
        """Hold no connection on any thread yet."""
        self._held = threading.local()

    def hold(self, *held: Connection) -> threading.Thread:
        self._held.connections = list(held)
        return threading.current_thread()

    def all(self, *, initialized_only: bool = False) -> list[Connection]:
        return getattr(self._held, "connections", [])


def fake_thread_connections(monkeypatch: pytest.MonkeyPatch) -> Connections:
    """Point the thread connection care at a fresh `Connections` for the test."""
    held = Connections()
    monkeypatch.setattr(thread_connections, "connections", held)
    return held
