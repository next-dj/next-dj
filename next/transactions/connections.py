"""The close of the Django connections a thread opened, before the thread ends."""

from contextlib import suppress

from django.db import DatabaseError, InterfaceError, connections
from django.db.backends.base.base import BaseDatabaseWrapper


def close(conn: BaseDatabaseWrapper) -> None:
    """Close one connection, a failing close leaving it closed all the same."""
    with suppress(DatabaseError, InterfaceError):
        conn.close()


def close_connections() -> None:
    """Close every connection this thread opened, as a thread that ends holds none."""
    for conn in connections.all(initialized_only=True):
        close(conn)


__all__ = ["close", "close_connections"]
