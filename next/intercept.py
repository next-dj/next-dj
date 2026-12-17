"""The table of intercepting routes, which page serves a zone over a routed target."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Any, Final, Self, overload, override

from next.caches import SERIALS, lock, rlock
from next.grammar import is_intercept_name
from next.ports import route_access_slot


if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path


@dataclass(frozen=True, slots=True)
class Intercept:
    """One intercept page bound to the routed page whose zone GETs it may serve.

    `marker` is the prefix of its marked directory, such as `(.)` or `(...)`.
    """

    target_file: Path
    file: Path
    marker: str

    @property
    def host(self) -> Path:
        """Return the parent of the marked directory, whose pages link to the layer.

        The router publishes a rule only for a page below a marked directory.
        """
        marked = next(
            parent for parent in self.file.parents if is_intercept_name(parent.name)
        )
        return marked.parent


class _Settled(cached_property[int]):
    """A version its table stores as a plain attribute once a fill settles it.

    Only `_fill` and `publish` write the attribute and `clear` drops it, so a read
    between a clear and the next fill runs the getter and stores nothing.
    """

    @overload
    def __get__(self, instance: None, owner: type[Any] | None = None) -> Self: ...

    @overload
    def __get__(self, instance: object, owner: type[Any] | None = None) -> int: ...

    @override
    def __get__(self, instance: object, owner: type[Any] | None = None) -> Self | int:
        """Return what the getter reads, the descriptor itself on the class."""
        return self if instance is None else self.func(instance)


class InterceptTable:
    """Intercept rules indexed by their target page and by their own file.

    A publish swaps each index in one assignment, so a reader never sees half a root.
    """

    def __init__(self, source: Callable[[], bool] | None = None) -> None:
        """Start empty, filled by `source` on the first read after each clear.

        `source` publishes every page tree and answers `False` while it cannot yet.
        """
        self._by_root: dict[Path, tuple[Intercept, ...]] = {}
        self._by_target: dict[Path, tuple[Intercept, ...]] = {}
        self._by_file: dict[str, Intercept] = {}
        self._version = self._cleared = SERIALS.draw()
        self._lock = lock()
        self._source = source
        self._filled: int | None = None
        self._filling = False
        self._fill_lock = rlock()

    @_Settled
    def version(self) -> int:
        """Return the version of the filled table, drawn from `SERIALS` on a change.

        A read fills the table first, so a memo never stamps a table half filled.
        """
        return self._fill()

    def _changed(self) -> int:
        """Draw the version of a change just made."""
        version = self._version = SERIALS.draw()
        return version

    @property
    def generation(self) -> int:
        """Return the version of the last clear, which a walk reads before it starts."""
        return self._cleared

    def publish(
        self, root: Path, rules: Iterable[Intercept], *, generation: int | None = None
    ) -> bool:
        """Replace the rules of the page root `root` by `rules`, `True` if they differ.

        A walk begun before the last clear passes its stale `generation` and is dropped.
        """
        published = tuple(set(rules))
        with self._lock:
            if generation is not None and generation != self._cleared:
                return False
            if frozenset(self._by_root.get(root, ())) == frozenset(published):
                self._by_root = {**self._by_root, root: published}
                return False
            self._swap(root, published)
            version = self._changed()
            if self._filled == self._cleared:
                self.version = version
        return True

    def _swap(self, root: Path, published: tuple[Intercept, ...]) -> None:
        """Replace one root and reindex only the targets it touches, the lock held."""
        dropped = frozenset(self._by_root.get(root, ()))
        by_target = dict(self._by_target)
        touched = {rule.target_file for rule in (*dropped, *published)}
        for target in touched:
            kept = (rule for rule in by_target.get(target, ()) if rule not in dropped)
            found = sorted(
                (*kept, *(r for r in published if r.target_file == target)),
                key=lambda rule: rule.file,
            )
            if found:
                by_target[target] = tuple(found)
            else:
                by_target.pop(target, None)
        by_file = dict(self._by_file)
        for rule in dropped:
            by_file.pop(str(rule.file), None)
        by_file.update((str(rule.file), rule) for rule in published)
        self._by_root = {**self._by_root, root: published}
        self._by_target = by_target
        self._by_file = by_file

    def holds(self, root: Path) -> bool:
        """Return whether the page root `root` published since the last clear."""
        return root in self._by_root

    def _fill(self) -> int:
        """Fill the table from its source once per clear, a read inside taking it as is.

        Another thread waits on the lock, and a clear during a fill keeps it unfilled.
        """
        with self._fill_lock:
            generation = self._cleared
            if self._filled == generation or self._filling:
                return self._version
            self._filling = True
            try:
                filled = self._source is None or self._source()
            finally:
                self._filling = False
            with self._lock:
                if filled and generation == self._cleared:
                    self._filled = generation
                    self.version = self._version
                return self._version

    def of(self, target_file: Path) -> tuple[Intercept, ...]:
        """Return the rules over `target_file` in file order, one dict get on a miss."""
        if self._filled != self._cleared:
            self._fill()
        return self._by_target.get(target_file, ())

    def rule_for(self, file: Path | str) -> Intercept | None:
        """Return the rule of the intercept page `file`, `None` for any other page.

        A render names its page by the string path, so the index keys that spelling.
        """
        if self._filled != self._cleared:
            self._fill()
        return self._by_file.get(str(file))

    def all(self) -> tuple[Intercept, ...]:
        """Return every published rule, grouped by target and in file order."""
        if self._filled != self._cleared:
            self._fill()
        return tuple(rule for rules in self._by_target.values() for rule in rules)

    def clear(self) -> None:
        """Drop every rule as a change, so the next read fills every root again."""
        with self._lock:
            self.__dict__.pop("version", None)
            self._by_root = {}
            self._by_target = {}
            self._by_file = {}
            self._cleared = self._changed()


def _routed() -> bool:
    """Publish every page tree the live routers route, `False` before startup."""
    access = route_access_slot.peek()
    if access is None:
        return False
    access.publish_intercepts()
    return True


intercepts: Final = InterceptTable(_routed)
"""The process-wide table the file routers fill and zone GETs read."""


__all__ = ["Intercept", "InterceptTable", "intercepts"]
