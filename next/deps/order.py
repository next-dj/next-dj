"""The run order of the context callables of one file, each after the ones it reads."""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple


if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from .reads import Analysis


class FileOrder(NamedTuple):
    """The positions of the callables of one file in run order.

    `cycle` holds the keys of the first circle of reads, the first one repeated last.
    `reads` holds for each position the ones it reads, every earlier one if unknown.
    """

    indices: tuple[int, ...]
    cycle: tuple[str, ...]
    reads: tuple[tuple[int, ...], ...]

    def readers(self) -> tuple[frozenset[int], ...]:
        """Return the readers of each position, directly or through others."""
        found: list[set[int]] = [set() for _ in self.indices]
        for reader in reversed(self.indices):
            for read in self.reads[reader]:
                found[read] |= {reader, *found[reader]}
        return tuple(map(frozenset, found))


class _Walk:
    """A depth-first walk placing each callable after every one it reads."""

    __slots__ = ("cycle", "path", "placed", "reads")

    def __init__(self, reads: Sequence[tuple[int, ...]]) -> None:
        """Start with nothing placed, `reads` holding the positions each one reads."""
        self.reads = reads
        self.placed: dict[int, None] = {}
        self.path: list[int] = []
        self.cycle: tuple[int, ...] = ()

    def place(self, index: int) -> None:
        """Place what `index` reads and then `index`, a read closing a circle aside."""
        if index in self.placed:
            return
        path = self.path
        if index in path:
            self.cycle = self.cycle or (*path[path.index(index) :], index)
            return
        path.append(index)
        for read in self.reads[index]:
            self.place(read)
        path.pop()
        self.placed[index] = None


def file_order(
    callables: Sequence[tuple[str | None, Callable[..., object]]], analysis: Analysis
) -> FileOrder:
    """Return the run order of `callables`, the `None` key naming the keyless one.

    The keyless one leads and the rest keep the order of the file, each after what it
    reads. A read of its own key is answered from outside the file, and a provider
    silent on its reads moves nothing, as it would hold back every guard of a project.
    """
    found = [analysis.callable_reads(func, frozenset()) for _key, func in callables]
    walk = _Walk(
        [
            tuple(
                index
                for index, (key, _func) in enumerate(callables)
                if key is not None and key != own and key in reads.keys
            )
            for (own, _reader), reads in zip(callables, found, strict=True)
        ]
    )
    roots = sorted(
        range(len(callables)), key=lambda index: callables[index][0] is not None
    )
    for root in roots:
        walk.place(root)
    keys = (callables[index][0] for index in walk.cycle)
    placed = tuple(walk.placed)
    return FileOrder(
        placed,
        tuple(key for key in keys if key is not None),
        tuple(
            placed[: placed.index(index)] if reads.every else walk.reads[index]
            for index, reads in enumerate(found)
        ),
    )


def keyed_first(keys: Sequence[str | None]) -> frozenset[str]:
    """Return the keys that run before the keyless callable, none without one.

    Its dict never overwrites them, so a keyed value stands in either order.
    """
    before = keys[: keys.index(None)] if None in keys else ()
    return frozenset(key for key in before if key is not None)


__all__ = ["FileOrder", "file_order", "keyed_first"]
