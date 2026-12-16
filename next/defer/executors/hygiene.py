"""The execute wrappers a pool thread gives back after each task, none outliving it."""

from collections.abc import Callable

from django.db import connections


type Wrappers = dict[str, list[Callable[..., object]]]


def wrappers() -> Wrappers:
    """Return the execute wrappers of every connection this thread has opened."""
    return {
        conn.alias: list(conn.execute_wrappers)
        for conn in connections.all(initialized_only=True)
    }


def restore_wrappers(saved: Wrappers) -> None:
    """Put back the execute wrappers each connection had before a task, none if new."""
    for conn in connections.all(initialized_only=True):
        conn.execute_wrappers = list(saved.get(conn.alias, ()))


__all__ = ["Wrappers", "restore_wrappers", "wrappers"]
