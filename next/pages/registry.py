"""Per-`page.py` context-callable registry, keyed by the file that declared each one."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Final, NamedTuple, override

from next.caches import SETTINGS, PageCache, Registry, rlock
from next.deps.cache import render_dep_cache
from next.deps.order import file_order, keyed_first
from next.deps.reads import Analysis
from next.deps.resolver import current_resolver
from next.intercept import intercepts
from next.introspect import (
    MisattributedContext,
    MisattributionLog,
    callable_name,
    is_async_callable,
    is_coroutine_callable,
    refuse_async,
)
from next.seeding import (
    DEP_CACHE_KEY,
    JS_CONTEXT_KEY,
    JS_SERIALIZERS_KEY,
    METADATA_KEY,
    REQUEST_KEY,
)

from .gating import page_guards
from .graph import (
    ContextCycle,
    ContextGraph,
    RunOrder,
    Selection,
    Step,
    acollect,
    collect,
    compile_graph,
    select,
)
from .lineage import LineRole, lineage
from .processors import processor_names
from .signals import context_registered


if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from pathlib import Path

    from django.http import HttpRequest

    from next.deps.providers import ContextReads
    from next.serializers import JsonSerializer

    from .context import ContextResult


class PageContextEntry(NamedTuple):
    """One context callable registered for a `page.py` file.

    `guard=True` runs it before the shell of a deferred page boundary.
    """

    func: Callable[..., Any]
    inherit_context: bool
    serialize: bool
    serializer: JsonSerializer | None = None
    is_async: bool = False
    guard: bool = False


class ContextBinding(NamedTuple):
    """One registered `@context` with its key and name, as the checks read it."""

    key: str | None
    name: str
    func: Callable[..., Any]
    inherits: bool = False


logger = logging.getLogger(__name__)

_GIVEN: Final = frozenset(
    {DEP_CACHE_KEY, JS_CONTEXT_KEY, JS_SERIALIZERS_KEY, METADATA_KEY, REQUEST_KEY}
)
"""The names a page render sets after its callables, so no callable writes them.

The template paths and the URL kwargs come first, which a keyless callable overrides.
"""


type _OrderedEntries = tuple[tuple[str | None, PageContextEntry], ...]


class _Block(NamedTuple):
    """Callables of one file ordered among themselves, and the circle they close."""

    entries: _OrderedEntries
    cycle: ContextCycle | None


def _block(file_path: Path, entries: _OrderedEntries, analysis: Analysis) -> _Block:
    """Order `entries` of `file_path`, each after the ones among them it reads."""
    found = file_order([(key, entry.func) for key, entry in entries], analysis)
    cycle = ContextCycle(file_path, found.cycle) if found.cycle else None
    return _Block(tuple(entries[index] for index in found.indices), cycle)


class _PageOrder(NamedTuple):
    """The callables of one file in run order, the block its descendants run leading.

    `shielded` names the keyed values the keyless callable's merge must not overwrite.
    """

    entries: _OrderedEntries
    shielded: frozenset[str]
    cycle: ContextCycle | None
    passed: _Block


def _page_order(
    file_path: Path, entries: dict[str | None, PageContextEntry], analysis: Analysis
) -> _PageOrder:
    """Order the callables of a file, the inheritable ones first as one block.

    Descendants run that block alone, so they see the values the page itself sees.
    """
    items = entries.items()
    inheritable = tuple(item for item in items if item[1].inherit_context)
    own = tuple(item for item in items if not item[1].inherit_context)
    passed = _block(file_path, inheritable, analysis)
    kept = _block(file_path, own, analysis)
    ordered = passed.entries + kept.entries
    shielded = keyed_first([key for key, _entry in ordered])
    return _PageOrder(ordered, shielded, passed.cycle or kept.cycle, passed)


def _keyed(entries: _OrderedEntries) -> frozenset[str]:
    """Return every key the callables of `entries` give under a name of their own."""
    return frozenset(key for key, _entry in entries if key is not None)


class _Asked(NamedTuple):
    """The graph an admission of one page runs, `None` when it asks nothing.

    It carries the stamps `graph` checks, read before the build, so a write voids it.
    """

    version: int
    table: int
    resolver: int
    graph: ContextGraph | None


class _Group(NamedTuple):
    """The callables one ancestor of a line gives a render, with how they merge.

    `base` marks the target of an intercept, `published` whether `serialize` holds.
    """

    level: int
    entries: _OrderedEntries
    shielded: frozenset[str]
    base: bool
    published: bool
    cycle: ContextCycle | None


def _step(
    key: str | None,
    entry: PageContextEntry,
    group: int,
    shielded: frozenset[str],
    *,
    owned: frozenset[str] = frozenset(),
    base: bool = False,
    published: bool = True,
) -> Step:
    """Return the graph step of one registered callable."""
    return Step(
        key=key,
        func=entry.func,
        is_async=entry.is_async,
        serialize=published and entry.serialize,
        serializer=entry.serializer,
        group=group,
        guard=entry.guard,
        inherits=entry.inherit_context,
        base=base,
        shields=shielded if key is None else frozenset(),
        owned=owned if key is None else frozenset(),
    )


class PageContextRegistry(Registry):
    """Register per-`page.py` context callables and merge their output.

    A write swaps in a new bucket under a lock, so a reader iterates one never mutated.
    """

    def __init__(self, on_change: Callable[[], None] | None = None) -> None:
        """Start with an empty registry, calling `on_change` after every write."""
        super().__init__()
        self._on_change = on_change
        self._write = rlock()
        self._context_registry: dict[Path, dict[str | None, PageContextEntry]] = {}
        # Keyless callables share the `None` slot, so overwrites feed `next.pages.E008`.
        self._keyless_conflicts: dict[Path, list[str]] = {}
        self._misattributions = MisattributionLog()
        # Bounded, each entry stamped before its build, so one overtaken never serves.
        self._merge_order: PageCache[Path, tuple[int, int, _PageOrder]] = PageCache()
        self._inheritable: PageCache[Path, tuple[int, int, int, tuple[_Group, ...]]] = (
            PageCache()
        )
        self._graphs: PageCache[Path, ContextGraph] = PageCache()
        self._steps: PageCache[Path, tuple[int, int, int, RunOrder]] = PageCache()
        self._asked: PageCache[Path, _Asked] = PageCache()
        self._selections: PageCache[tuple[Path, frozenset[str]], Selection] = PageCache(
            depends=(SETTINGS,)
        )

    @override
    def changed(self) -> int:
        """Draw the version so the per-path memos rebuild, and report the write."""
        version = super().changed()
        if self._on_change is not None:
            self._on_change()
        return version

    @override
    def clear(self) -> None:
        """Drop every registered context so the next import repopulates it."""
        with self._write:
            self._context_registry = {}
            self._keyless_conflicts = {}
            self._misattributions.clear()

    @override
    def reset(self) -> None:
        """Drop every registered context as one write.

        Re-executing a `page.py` overwrites only declared keys, so removed ones linger.
        """
        with self._write:
            super().reset()

    def misattributed(self) -> tuple[MisattributedContext, ...]:
        """Return every registration bound to a file other than the one running it."""
        return self._misattributions.entries()

    def note_misattribution(
        self, registered_from: Path, declared_in: Path, func: Callable[..., Any]
    ) -> None:
        """Record a `@context` whose callable was declared outside the running file.

        Binds to `declared_in`, never rendered by `registered_from` (`next.pages.E015`).
        """
        self._misattributions.record(registered_from, declared_in, func)

    def registered_names(self) -> dict[Path, tuple[str, ...]]:
        """Return the callable names registered per file, for the diagnostics."""
        return {
            file_path: tuple(callable_name(entry.func) for entry in entries.values())
            for file_path, entries in self._context_registry.items()
        }

    def context_bindings(self) -> dict[Path, tuple[ContextBinding, ...]]:
        """Return the callables registered per file with their keys, for the checks."""
        return {
            file_path: tuple(
                ContextBinding(
                    key, callable_name(entry.func), entry.func, entry.inherit_context
                )
                for key, entry in entries.items()
            )
            for file_path, entries in self._context_registry.items()
        }

    def keyless_conflicts(self) -> dict[Path, tuple[str, ...]]:
        """Return the keyless callables that overwrote one another, per file."""
        return {
            file_path: tuple(names)
            for file_path, names in self._keyless_conflicts.items()
        }

    def serialized_keys(self) -> dict[Path, tuple[str, ...]]:
        """Return the keys every keyed `serialize=True` callable publishes, per file.

        A keyless one spreads the keys of its result at render time and declares none.
        """
        return {
            file_path: tuple(
                key
                for key, entry in entries.items()
                if key is not None and entry.serialize
            )
            for file_path, entries in self._context_registry.items()
        }

    def published(self, file_path: Path) -> dict[str, JsonSerializer | None] | None:
        """Return each name a full render of `file_path` serializes with its serializer.

        None when a keyless `serialize=True` callable spreads names only a run reveals.
        """
        entries = self._context_registry.get(file_path, {})
        keyless = entries.get(None)
        if keyless is not None and keyless.serialize:
            return None
        return {
            key: entry.serializer
            for key, entry in entries.items()
            if key is not None and entry.serialize
        }

    def passes_context(self, file_path: Path) -> bool:
        """Return whether `file_path` registers an `inherit_context=True` callable."""
        entries = self._context_registry.get(file_path, {})
        return any(entry.inherit_context for entry in entries.values())

    def register_context(
        self,
        file_path: Path,
        key: str | None,
        func: Callable[..., Any],
        *,
        inherit_context: bool = False,
        serialize: bool = False,
        serializer: JsonSerializer | None = None,
    ) -> None:
        """Bind `func` to `file_path` with keyed or dict-merge semantics.

        An async generator is refused.
        """
        is_async = False
        if is_async_callable(func):
            is_async = is_coroutine_callable(func)
            if not is_async:
                refuse_async(func, "@context callable")
        entry = PageContextEntry(
            func=func,
            inherit_context=inherit_context,
            serialize=serialize,
            serializer=serializer,
            is_async=is_async,
        )
        with self._write:
            bucket = self._context_registry.get(file_path, {})
            existing = bucket.get(None)
            # Compare by name so a re-executed module (same name) is not a conflict.
            if key is None and existing is not None:
                existing_name = callable_name(existing.func)
                new_name = callable_name(func)
                if existing_name != new_name:
                    conflicts = self._keyless_conflicts.get(file_path, [existing_name])
                    self._keyless_conflicts[file_path] = [*conflicts, new_name]
            self._context_registry[file_path] = {**bucket, key: entry}
            self.changed()
        context_registered.send(
            sender=PageContextRegistry, file_path=file_path, key=key
        )

    def declare_guard(self, file_path: Path, key: str | None, *, guard: bool) -> None:
        """Record whether the `key` callable of `file_path` guards a gated shell."""
        with self._write:
            bucket = self._context_registry.get(file_path, {})
            entry = bucket.get(key)
            if entry is None or entry.guard is guard:
                return
            self._context_registry[file_path] = {
                **bucket,
                key: entry._replace(guard=guard),
            }
            self.changed()

    def collect_context(
        self,
        file_path: Path,
        request: HttpRequest | None = None,
        url_kwargs: Mapping[str, object] | None = None,
        *,
        dep_cache: dict[str, Any] | None = None,
        reads: ContextReads | None = None,
        groups: frozenset[int] | None = None,
    ) -> ContextResult:
        """Merge inherited ancestor page.py context with this file's context callables.

        Only the callables `reads` needs run, and `groups` cuts to those groups.
        """
        kwargs = {} if url_kwargs is None else url_kwargs
        narrowed = reads is not None and not reads.every
        graph = self.graph(file_path) if narrowed else None
        return collect(
            self.run_steps(file_path) if graph is None else graph,
            file_path,
            request=request,
            url_kwargs=kwargs,
            dep_cache=render_dep_cache(request) if dep_cache is None else dep_cache,
            selected=None if graph is None else self._selected(graph, file_path, reads),
            groups=groups,
        )

    async def acollect_context(
        self,
        file_path: Path,
        request: HttpRequest | None = None,
        url_kwargs: Mapping[str, object] | None = None,
        *,
        dep_cache: dict[str, Any] | None = None,
        reads: ContextReads | None = None,
        groups: frozenset[int] | None = None,
    ) -> ContextResult:
        """Merge what `collect_context` merges, overlapping independent async callables.

        The result equals the sequential one, as results merge in run order.
        """
        kwargs = {} if url_kwargs is None else url_kwargs
        graph = self.graph(file_path)
        return await acollect(
            graph,
            file_path,
            request=request,
            url_kwargs=kwargs,
            dep_cache=render_dep_cache(request) if dep_cache is None else dep_cache,
            selected=self._selected(graph, file_path, reads),
            groups=groups,
        )

    def selected(
        self, file_path: Path, reads: ContextReads | None
    ) -> frozenset[int] | None:
        """Return the steps a render reading `reads` runs, `None` for every step.

        Guards, the writers of a key read and `serialize=True` run, with their reads.
        """
        if reads is None or reads.every:
            return None
        return self._selected(self.graph(file_path), file_path, reads)

    def _selected(
        self, graph: ContextGraph, file_path: Path, reads: ContextReads | None
    ) -> frozenset[int] | None:
        """Return the steps of `graph` a render reading `reads` runs."""
        if reads is None or reads.every:
            return None
        return self._selection(graph, file_path, reads.keys).steps

    def unread(self, file_path: Path, reads: ContextReads | None) -> dict[str, str]:
        """Return each key a render reading `reads` leaves out, with its callable.

        A key some selected step provides stays in, whichever step provides it too.
        """
        graph = self.graph(file_path)
        selected = self._selected(graph, file_path, reads)
        if selected is None:
            return {}
        steps = graph.steps
        kept = {steps[index].key for index in selected}
        return {
            step.key: callable_name(step.func)
            for step in steps
            if step.key is not None and step.key not in kept
        }

    def _selection(
        self, graph: ContextGraph, file_path: Path, keys: frozenset[str]
    ) -> Selection:
        """Return the selection of a render reading `keys`, kept once per graph."""
        held = self._selections.get((file_path, keys))
        if held is not None and held.graph is graph:
            return held
        given = _GIVEN | processor_names()
        held = select(graph, keys, page_guards(graph, file_path).steps, given)
        self._selections[file_path, keys] = held
        return held

    def awaits(self, file_path: Path) -> bool:
        """Return whether a render of `file_path` runs an async context callable."""
        return any(step.is_async for step in self.run_steps(file_path).steps)

    def graph(self, file_path: Path) -> ContextGraph:
        """Return the dependency graph over the run order of `file_path`, memoised.

        It is built again once the registry, the providers or a binding it read moved.
        """
        active = current_resolver()
        order = self.run_steps(file_path)
        graph = self._graphs.get(file_path)
        if graph is not None and graph.steps is order.steps and graph.current(active):
            return graph
        graph = compile_graph(order.steps, active, order.cycle)
        self._graphs[file_path] = graph
        return graph

    def admission_graph(self, file_path: Path) -> ContextGraph | None:
        """Return the graph an admission of `file_path` runs, `None` if it asks nothing.

        A page that asks nothing answers from one memo, with no graph or run order read.
        A circle of reads is asked, so no action writes for a page that cannot render.
        """
        table = intercepts.version
        version = self.version
        resolver = current_resolver().version
        held = self._asked.get(file_path)
        if (
            held is not None
            and held.version == version
            and held.table == table
            and held.resolver == resolver
        ):
            return held.graph
        graph = self.graph(file_path)
        asks = graph.cycle is not None or page_guards(graph, file_path).asks
        asked = graph if asks else None
        self._asked[file_path] = _Asked(version, table, resolver, asked)
        return asked

    def run_steps(self, file_path: Path) -> RunOrder:
        """Return the steps a render of `file_path` runs, an ancestor a group each.

        The page's own steps follow in group `-1`, with what its keyless merge shields.
        An equal order keeps the held one, as a grant knows its steps by identity.
        """
        table = intercepts.version
        version = self.version
        resolver = current_resolver().version
        held = self._steps.get(file_path)
        if (
            held is not None
            and held[0] == version
            and held[1] == table
            and held[2] == resolver
        ):
            return held[3]
        groups = self._groups(file_path)
        steps = [
            _step(
                key,
                entry,
                group,
                found.shielded,
                base=found.base,
                published=found.published,
            )
            for group, found in enumerate(groups)
            for key, entry in found.entries
        ]
        own = self._page_order(file_path)
        owned = _keyed(own.entries)
        steps.extend(
            _step(key, entry, -1, own.shielded, owned=owned)
            for key, entry in own.entries
        )
        cycles = (*(found.cycle for found in groups), own.cycle)
        order = RunOrder(
            tuple(steps),
            any(step.guard for step in steps),
            next((cycle for cycle in cycles if cycle is not None), None),
        )
        if held is not None and held[3] == order:
            order = held[3]
        self._steps[file_path] = (version, table, resolver, order)
        return order

    def run_order(self, file_path: Path) -> _OrderedEntries:
        """Return every callable a render of `file_path` runs, in the order of the run.

        The callables the ancestors of its line give lead, root first.
        """
        inherited = tuple(
            item for found in self._groups(file_path) for item in found.entries
        )
        return inherited + self._page_order(file_path).entries

    def cycle(self, file_path: Path) -> ContextCycle | None:
        """Return the circle the callables of `file_path` close, `None` for none."""
        return self._page_order(file_path).cycle

    def _page_order(self, file_path: Path) -> _PageOrder:
        """Return this file's callables in the order its own merge consumes them."""
        version = self.version
        active = current_resolver()
        resolver = active.version
        held = self._merge_order.get(file_path)
        if held is not None and held[0] == version and held[1] == resolver:
            return held[2]
        entries = self._context_registry.get(file_path, {})
        order = _page_order(file_path, entries, Analysis(active))
        self._merge_order[file_path] = (version, resolver, order)
        return order

    def _groups(self, file_path: Path) -> tuple[_Group, ...]:
        """Return what every ancestor of the line of `file_path` runs, outermost first.

        The page itself is left out, because its own merge runs those callables.
        """
        table = intercepts.version
        version = self.version
        resolver = current_resolver().version
        held = self._inheritable.get(file_path)
        if (
            held is not None
            and held[0] == version
            and held[1] == table
            and held[2] == resolver
        ):
            return held[3]
        groups = tuple(self._inherited(file_path))
        self._inheritable[file_path] = (version, table, resolver, groups)
        return groups

    def inherited_levels(self, file_path: Path) -> tuple[int, ...]:
        """Return how many directories above the page each inherited group sits.

        The order is the run order, so a group index of a failed run reads its level.
        """
        return tuple(found.level for found in self._groups(file_path))

    def _inherited(self, file_path: Path) -> Iterator[_Group]:
        """Yield what each ancestor of the line gives with its level, outermost first.

        The target of an intercept and the pages above it run without publishing.
        """
        line = lineage(file_path)
        published = line.target is None
        for member in line.pages:
            if member.role is LineRole.OWN:
                continue
            base = member.role is LineRole.BASE
            published = published or base
            if member.file not in self._context_registry:
                continue
            order = self._page_order(member.file)
            entries, cycle = (order.entries, order.cycle) if base else order.passed
            if entries:
                yield _Group(
                    member.level,
                    entries,
                    order.shielded if base else frozenset(),
                    base=base,
                    published=published and not base,
                    cycle=cycle,
                )
