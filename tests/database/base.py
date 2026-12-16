import sqlite3
import threading
from typing import Any, override

from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.backends.sqlite3 import base


class _Opened:
    """The connections a thread other than the main one opened, held until checked."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: list[tuple[sqlite3.Connection, threading.Thread]] = []
        self._kept: frozenset[threading.Thread] = frozenset()

    def keep(self, *threads: threading.Thread) -> None:
        """Pass the connections of `threads`, which live as long as the run does."""
        self._kept = frozenset(threads)

    def add(self, connection: sqlite3.Connection) -> None:
        thread = threading.current_thread()
        if thread not in self._kept:
            with self._lock:
                self._held.append((connection, thread))

    def unclosed(self) -> list[str]:
        """Name each connection a thread left open, closing it once the thread ended."""
        with self._lock:
            held, self._held = self._held, []
        left = [(conn, thread) for conn, thread in held if _open(conn)]
        for connection, thread in left:
            if not thread.is_alive():
                connection.close()
        return [f"an open database connection of the {t.name} thread" for _, t in left]


def _open(connection: sqlite3.Connection) -> bool:
    try:
        _ = connection.in_transaction
    except sqlite3.ProgrammingError:
        return False
    return True


opened = _Opened()


class DatabaseWrapper(base.DatabaseWrapper):
    """An in-memory sqlite whose close closes every connection but the main thread's.

    The main thread keeps the shared database alive, and `opened` notes what others open.
    """

    @override
    def get_new_connection(self, conn_params: dict[str, Any]) -> sqlite3.Connection:
        connection = super().get_new_connection(conn_params)
        if threading.current_thread() is not threading.main_thread():
            opened.add(connection)
        return connection

    @override
    def close(self) -> None:
        if threading.current_thread() is threading.main_thread():
            super().close()
            return
        self.validate_thread_sharing()
        BaseDatabaseWrapper.close(self)
