"""How a check or a command enters each served URLconf and names it in a message."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from django.urls import get_urlconf, set_urlconf

from next.urlconfs import served_urlconfs


if TYPE_CHECKING:
    from collections.abc import Iterator

    from next.urlconfs import Urlconf


@contextmanager
def active_urlconf(urlconf: Urlconf) -> Iterator[None]:
    """Make `urlconf` the active one for the block, as a request it answers does."""
    held = get_urlconf()
    set_urlconf(urlconf)
    try:
        yield
    finally:
        set_urlconf(held)


def several_urlconfs() -> bool:
    """Whether the project serves more than one URLconf, so a report names each."""
    return len(served_urlconfs()) > 1


def urlconf_name(urlconf: Urlconf, *, path: bool = False) -> str:
    """Return how a message names `urlconf`, a lone one as `ROOT_URLCONF`.

    `path` adds the dotted path of a lone one too.
    """
    if several_urlconfs():
        return f"the URLconf {urlconf!r}"
    return f"ROOT_URLCONF {urlconf!r}" if path else "ROOT_URLCONF"


def in_urlconf(urlconf: Urlconf | None) -> str:
    """Return the words placing a finding in `urlconf`, none for a lone or empty one."""
    return f" in the URLconf {urlconf!r}" if urlconf and several_urlconfs() else ""


__all__ = ["active_urlconf", "in_urlconf", "several_urlconfs", "urlconf_name"]
