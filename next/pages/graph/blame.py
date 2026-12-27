"""The inherited group a failed context run is blamed on, with what it settled."""

from __future__ import annotations

import contextvars
from contextlib import contextmanager
from typing import TYPE_CHECKING, cast

from .merge import spread


if TYPE_CHECKING:
    from collections.abc import Generator, Sequence


class Blame:
    """The inherited group a context run failed in, `-1` for the page's own ones.

    It also keeps each inherited result in run order, so a boundary can cut the shell.
    """

    __slots__ = ("group", "settled")

    def __init__(self) -> None:
        """Start on the page's own callables, which a failure elsewhere moves off."""
        self.group = -1
        self.settled: list[tuple[int, str | None, object]] = []

    def settle(self, group: int, key: str | None, value: object) -> None:
        """Keep what one callable of the inherited `group` returned."""
        self.settled.append((group, key, value))

    def level(self, inherited: tuple[int, ...]) -> int:
        """Return the directory of the failed group, `-1` for the page's own ones."""
        group = self.group
        return inherited[group] if 0 <= group < len(inherited) else -1

    def cut(self, groups: frozenset[int]) -> dict[str, object]:
        """Return the context the ancestor `groups` merged, in run order.

        A callable under a key an outer group gave ran for its answer or a sibling. The
        target of an intercept merges by another rule, and `groups_at` never names it.
        """
        merged: dict[str, object] = {}
        current = -1
        added: Sequence[str] = ()
        for group, key, value in self.settled:
            if group not in groups:
                continue
            if group != current:
                current = group
                added = ()
            if key is None:
                added = spread(merged, cast("dict[str, object]", value))
            elif key not in merged or key in added:
                merged[key] = value
        return merged


def groups_at(levels: tuple[int, ...], level: int) -> frozenset[int]:
    """Return the inherited groups `level` or more directories above the page.

    The target of an intercept runs first at the page's own level, so no prefix holds.
    """
    return frozenset(group for group, found in enumerate(levels) if found >= level)


blame_watch: contextvars.ContextVar[Blame | None] = contextvars.ContextVar(
    "next_context_blame", default=None
)


def blame(group: int) -> None:
    """Record that a callable of `group` failed, for the block `blaming` watches."""
    held = blame_watch.get()
    if held is not None:
        held.group = group


@contextmanager
def blaming() -> Generator[Blame]:
    """Watch the context runs of the block for the group a failure belongs to."""
    held = Blame()
    token = blame_watch.set(held)
    try:
        yield held
    finally:
        blame_watch.reset(token)


__all__ = ["Blame", "blame", "blame_watch", "blaming", "groups_at"]
