"""The compiled graph of a page context, each callable layered under what it reads."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from next.deps.reads import Analysis
from next.seeding import CSRF_KEY


if TYPE_CHECKING:
    from collections.abc import Iterator

    from next.deps.reads import CallableReads
    from next.deps.resolver import DependencyResolver

    from .merge import ContextCycle, Step


@dataclass(frozen=True, slots=True)
class ContextGraph:
    """The run order of a page split into layers of callables that read no sibling.

    An attribute an earlier callable sets on `request` is a read no edge can see.
    """

    steps: tuple[Step, ...]
    needs: tuple[frozenset[int], ...]
    layers: tuple[tuple[int, ...], ...]
    parallel: bool
    guarded: bool
    reads: tuple[frozenset[int], ...] = ()
    shared: frozenset[str] = frozenset()
    version: int = 0
    cycle: ContextCycle | None = None

    def current(self, resolver: DependencyResolver) -> bool:
        """Return whether `resolver` changed no provider or binding since the build."""
        return resolver.version == self.version


def closure(graph: ContextGraph, start: frozenset[int]) -> frozenset[int]:
    """Return `start` with every step its members read, directly or through others."""
    found = set(start)
    pending = list(start)
    while pending:
        for earlier in graph.needs[pending.pop()]:
            if earlier not in found:
                found.add(earlier)
                pending.append(earlier)
    return frozenset(found)


class Selection(NamedTuple):
    """The steps a render reading some keys runs, `None` standing for every step."""

    graph: ContextGraph
    steps: frozenset[int] | None


def _writers(graph: ContextGraph, key: str) -> Iterator[int]:
    """Yield the steps that may write the value a full render leaves under `key`.

    A keyless step of an ancestor fills only a name no keyed step took, while one of
    the page overrides any earlier value it is not shielded from, a URL kwarg too. The
    CSRF token stands in every context, so its read runs no keyless step.
    """
    steps = graph.steps
    keyed = [index for index, step in enumerate(steps) if step.key == key]
    yield from keyed
    if key == CSRF_KEY:
        return
    last = keyed[-1] if keyed else -1
    for index, step in enumerate(steps):
        if step.key is not None or index <= last:
            continue
        ancestor = step.group >= 0 and not step.base
        if (ancestor and keyed) or (not ancestor and key in step.shields):
            continue
        yield index


def select(
    graph: ContextGraph,
    keys: frozenset[str],
    guards: frozenset[int],
    given: frozenset[str],
) -> Selection:
    """Return the steps a render reading `keys` runs, with what those steps read.

    It starts from the writers of each key, the `guards` and every `serialize=True`
    step. A `given` name is set after every step, so no step writes what it reads.
    """
    steps = graph.steps
    start = set(guards)
    start.update(index for index, step in enumerate(steps) if step.serialize)
    for key in keys - given:
        start.update(_writers(graph, key))
    chosen = closure(graph, frozenset(start))
    return Selection(graph, None if len(chosen) == len(steps) else chosen)


def _needs(steps: tuple[Step, ...], index: int, reads: CallableReads) -> frozenset[int]:
    """Return the earlier steps whose result the step at `index` reads.

    An inherited keyed step reads the keys before it to decide whether it runs at all,
    and a guard step, which always runs, to leave the value an outer file gave in place.
    """
    step = steps[index]
    decides = step.group >= 0 and step.key is not None and not step.base
    by_name = bool(reads.keys)
    found: set[int] = set()
    for earlier, before in enumerate(steps[:index]):
        if reads.every:
            found.add(earlier)
        elif before.key is None:
            if by_name or (decides and before.group >= 0):
                found.add(earlier)
        elif before.key in reads.keys or (
            decides and before.group >= 0 and before.key == step.key
        ):
            found.add(earlier)
    return frozenset(found)


def _named(
    steps: tuple[Step, ...], index: int, direct: frozenset[str]
) -> frozenset[int]:
    """Return the earlier keyed steps whose key a parameter of `index` names."""
    return frozenset(
        earlier
        for earlier, before in enumerate(steps[:index])
        if before.key is not None and before.key in direct
    )


def compile_graph(
    steps: tuple[Step, ...],
    resolver: DependencyResolver,
    cycle: ContextCycle | None = None,
) -> ContextGraph:
    """Compile the layers of `steps`, each step one layer below the last it reads.

    The `cycle` of their run order travels along, so a run of the graph refuses it.
    """
    analysis = Analysis(resolver)
    needs: list[frozenset[int]] = []
    named: list[frozenset[int]] = []
    levels: list[int] = []
    counts: Counter[str] = Counter()
    for index, step in enumerate(steps):
        reads = analysis.callable_reads(step.func, frozenset())
        found = _needs(steps, index, reads)
        needs.append(found)
        named.append(_named(steps, index, reads.direct))
        counts.update(reads.names)
        levels.append(1 + max((levels[earlier] for earlier in found), default=-1))
    by_level: dict[int, list[int]] = {}
    for index, level in enumerate(levels):
        by_level.setdefault(level, []).append(index)
    layers = tuple(tuple(by_level[level]) for level in range(len(by_level)))
    parallel = any(
        sum(steps[index].is_async for index in layer) > 1 for layer in layers
    )
    return ContextGraph(
        steps,
        tuple(needs),
        layers,
        parallel,
        any(step.guard for step in steps),
        reads=tuple(named),
        shared=frozenset(name for name, count in counts.items() if count > 1),
        version=analysis.version,
        cycle=cycle,
    )


__all__ = ["ContextGraph", "Selection", "closure", "compile_graph", "select"]
