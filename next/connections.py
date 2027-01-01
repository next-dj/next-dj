"""The care of the Django connections a thread opened, between calls and as it ends."""

import logging
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress

from django.db import DatabaseError, InterfaceError, connections
from django.db.backends.base.base import BaseDatabaseWrapper


logger = logging.getLogger(__name__)


def close(conn: BaseDatabaseWrapper) -> None:
    """Close one connection, a failing close leaving it closed all the same."""
    with suppress(DatabaseError, InterfaceError):
        conn.close()


def close_connections() -> None:
    """Close every connection this thread opened, as a thread that ends holds none."""
    for conn in connections.all(initialized_only=True):
        close(conn)


def _loose() -> list[BaseDatabaseWrapper]:
    """Return the connections of this thread that stand outside every atomic block."""
    held = connections.all(initialized_only=True)
    return [conn for conn in held if not conn.in_atomic_block]


def return_connections() -> None:
    """Close every open loose connection of this thread, whose stream waits for long.

    `CONN_MAX_AGE` does not count, as Django gives them back only once a stream ended.
    """
    for conn in connections.all(initialized_only=True):
        if conn.connection is not None and not conn.in_atomic_block:
            close(conn)


def refresh(conn: BaseDatabaseWrapper) -> None:
    """Close `conn` when broken or past `CONN_MAX_AGE`, rearming its health check.

    It is the check Django runs on every connection as a request starts and finishes.
    """
    with suppress(DatabaseError, InterfaceError):
        conn.close_if_unusable_or_obsolete()


def refresh_connections() -> None:
    """Run the request-boundary check on every loose connection of this thread."""
    for conn in _loose():
        refresh(conn)


def release_connections(discarded: set[str]) -> None:
    """Discard a connection a call left in an atomic block, check the others.

    `discarded` holds the aliases already warned of, each warned of once per owner.
    """
    for conn in connections.all(initialized_only=True):
        if conn.in_atomic_block:
            _discard(conn, discarded)
        else:
            refresh(conn)


def _discard(conn: BaseDatabaseWrapper, discarded: set[str]) -> None:
    """Close `conn`, ending its transaction, and drop it so the thread opens a new one.

    Closed inside a block whose `Atomic` the call dropped, the old wrapper stays marked.
    """
    if conn.alias not in discarded:
        discarded.add(conn.alias)
        logger.warning(
            "A call left the %r connection inside an atomic block, so its thread "
            "closed it, which rolls its transaction back.",
            conn.alias,
        )
    close(conn)
    del connections[conn.alias]


@contextmanager
def wrapping(
    conn: BaseDatabaseWrapper, wrapper: Callable[..., object]
) -> Generator[None]:
    """Install `wrapper` on `conn` for the block, removing that one wrapper on exit.

    Django's `execute_wrapper` pops the last one, which is another once lifetimes cross.
    """
    conn.execute_wrappers.append(wrapper)
    try:
        yield
    finally:
        installed = conn.execute_wrappers
        for index in range(len(installed) - 1, -1, -1):
            if installed[index] is wrapper:
                del installed[index]
                break


def checked[R](call: Callable[[], R], discarded: set[str]) -> R:
    """Run `call` between the connection checks a request runs as it starts and ends."""
    refresh_connections()
    try:
        return call()
    finally:
        release_connections(discarded)


__all__ = [
    "checked",
    "close",
    "close_connections",
    "refresh",
    "refresh_connections",
    "release_connections",
    "return_connections",
    "wrapping",
]
