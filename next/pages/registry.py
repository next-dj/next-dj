"""Per-`page.py` context-callable registry, keyed by the file that declared each one."""

from __future__ import annotations

import logging
from itertools import takewhile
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
    refuse_repeated,
)
from next.seeding import (
    DEP_CACHE_KEY,
    JS_CONTEXT_KEY,
    JS_SERIALIZERS_KEY,
    METADATA_KEY,
    REQUEST_KEY,
)

from .gating import loads_row, page_guards, reask_guards
from .graph import (
    ContextCycle,
    ContextGraph,
    RunOrder,
    SectionOrder,
    Selection,
    Step,
    acollect,
    collect,
    compile_graph,
    select,
)
from .lineage import HostSection, LinePage, LineRole, lineage
from .processors import processor_names
from .signals import context_registered


if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping
    from pathlib import Path

    from django.http import HttpRequest

    from next.deps.order import FileOrder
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


class _Hold(NamedTuple):
    """What keeps an inherited callable running once an outer file took its key.

    `taken` says one did, and the fields go to the `Step` fields of the same names.
    """

    pinned: bool
    readers: frozenset[str]
    taken: bool = False

    def below(self, key: str | None, given: frozenset[str]) -> _Hold:
        """Return the hold on the callable of `key` below files that gave `given`."""
        return _Hold(self.pinned, self.readers - given, key in given)


_NO_HOLD: Final = _Hold(pinned=False, readers=frozenset())


class _Block(NamedTuple):
    """Callables of one file ordered among themselves, and the circle they close."""

    entries: _OrderedEntries
    cycle: ContextCycle | None


def _block(
    file_path: Path, entries: _OrderedEntries, analysis: Analysis
) -> tuple[_Block, FileOrder]:
    """Order `entries` of `file_path`, each after the ones among them it reads."""
    found = file_order([(key, entry.func) for key, entry in entries], analysis)
    cycle = ContextCycle(file_path, found.cycle) if found.cycle else None
    return _Block(tuple(entries[index] for index in found.indices), cycle), found


def _holds(
    entries: _OrderedEntries, order: FileOrder, analysis: Analysis
) -> tuple[_Hold, ...]:
    """Return the hold of each of `entries` in run order, from what reads it.

    A keyless reader, a guard step or a row always runs, so what it reads does too.
    """
    names = [
        None if entry.guard or loads_row(entry.func, analysis) else key
        for key, entry in entries
    ]
    readers = order.readers()
    found: list[_Hold] = []
    for index in order.indices:
        keys = {names[reader] for reader in readers[index]}
        pinned = entries[index][1].guard or None in keys
        found.append(_Hold(pinned, frozenset(key for key in keys if key is not None)))
    return tuple(found)


class _PageOrder(NamedTuple):
    """The callables of one file in run order, the block its descendants run leading.

    `shielded` names the keyed values the keyless callable's merge must not overwrite,
    and `holds` keeps the callables of the leading block under a taken key.
    """

    entries: _OrderedEntries
    shielded: frozenset[str]
    cycle: ContextCycle | None
    passed: _Block
    holds: tuple[_Hold, ...]


def _page_order(
    file_path: Path, entries: dict[str | None, PageContextEntry], analysis: Analysis
) -> _PageOrder:
    """Order the callables of a file, the inheritable ones first as one block.

    Descendants run that block alone, so they see the values the page itself sees.
    """
    items = entries.items()
    inheritable = tuple(item for item in items if item[1].inherit_context)
    own = tuple(item for item in items if not item[1].inherit_context)
    passed, order = _block(file_path, inheritable, analysis)
    kept, _order = _block(file_path, own, analysis)
    ordered = passed.entries + kept.entries
    shielded = keyed_first([key for key, _entry in ordered])
    holds = _holds(inheritable, order, analysis)
    return _PageOrder(ordered, shielded, passed.cycle or kept.cycle, passed, holds)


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
    holds: tuple[_Hold, ...]


def _step(
    item: tuple[str | None, PageContextEntry],
    group: int,
    shielded: frozenset[str],
    *,
    owned: frozenset[str] = frozenset(),
    base: bool = False,
    published: bool = True,
    hold: _Hold = _NO_HOLD,
) -> Step:
    """Return the graph step of one registered callable."""
    key, entry = item
    return Step(
        key=key,
        func=entry.func,
        is_async=entry.is_async,
        serialize=published and entry.serialize and not hold.taken,
        serializer=entry.serializer,
        group=group,
        guard=entry.guard,
        inherits=entry.inherit_context,
        base=base,
        shields=shielded if key is None else frozenset(),
        owned=owned if key is None else frozenset(),
        taken=hold.taken,
        pinned=hold.pinned,
        readers=hold.readers,
    )


def _inherited_steps(groups: Iterable[_Group]) -> tuple[Step, ...]:
    """Return the steps `groups` pass down in run order, numbered by their group.

    A target merges over what it inherits, so no key is taken from it.
    """
    steps: list[Step] = []
    given: frozenset[str] = frozenset()
    for group, found in enumerate(groups):
        steps.extend(
            _step(
                item,
                group,
                found.shielded,
                base=found.base,
                published=found.published,
                hold=hold if found.base else hold.below(item[0], given),
            )
            for item, hold in zip(found.entries, found.holds, strict=True)
        )
        given |= _keyed(found.entries)
    return tuple(steps)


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
        self._misattributions = MisattributionLog()
        # Bounded, each entry stamped before its build, so one overtaken never serves.
        self._merge_order: PageCache[Path, tuple[int, int, _PageOrder]] = PageCache()
        self._inheritable: PageCache[Path, tuple[int, int, int, tuple[_Group, ...]]] = (
            PageCache()
        )
        # The whole order is compared, as two orders with no callable have equal steps.
        self._graphs: PageCache[Path, tuple[RunOrder, ContextGraph]] = PageCache()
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
        guard: bool = False,
    ) -> None:
        """Bind `func` to `file_path` with keyed or dict-merge semantics.

        An async generator is refused, and so is a key the running file already gave.
        """
        is_async = False
        if is_async_callable(func):
            is_async = is_coroutine_callable(func)
            if not is_async:
                refuse_async(func, "@context callable")
        refuse_repeated("@context", file_path, key, func)
        entry = PageContextEntry(
            func=func,
            inherit_context=inherit_context,
            serialize=serialize,
            serializer=serializer,
            is_async=is_async,
            guard=guard,
        )
        with self._write:
            bucket = self._context_registry.get(file_path, {})
            self._context_registry[file_path] = {**bucket, key: entry}
            self.changed()
        context_registered.send(
            sender=PageContextRegistry, file_path=file_path, key=key
        )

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
        held = self._graphs.get(file_path)
        if held is not None and held[0] is order and held[1].current(active):
            return held[1]
        graph = compile_graph(order, active)
        self._graphs[file_path] = (order, graph)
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

    def ask_again(
        self,
        file_path: Path,
        request: HttpRequest | None,
        url_kwargs: Mapping[str, object],
        dep_cache: dict[str, Any],
    ) -> None:
        """Ask an intercept ahead of a render its last admission does not cover."""
        if request is not None and intercepts.rule_for(file_path) is not None:
            graph = self.graph(file_path)
            reask_guards(graph, file_path, request, url_kwargs, dep_cache)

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
        own = self._page_order(file_path)
        owned = _keyed(own.entries)
        steps = (
            *_inherited_steps(groups),
            *(_step(item, -1, own.shielded, owned=owned) for item in own.entries),
        )
        cycles = (*(found.cycle for found in groups), own.cycle)
        order = RunOrder.of(steps, cycles, self._section(file_path, steps))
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
            yield from self._group(member, base=base, published=published and not base)

    def _group(
        self, member: LinePage, *, base: bool = False, published: bool = False
    ) -> Iterator[_Group]:
        """Yield what the file of `member` gives the pages below it, if anything."""
        if member.file not in self._context_registry:
            return
        order = self._page_order(member.file)
        (entries, cycle), holds = order.passed, order.holds
        if base:
            entries, cycle = order.entries, order.cycle
            holds = (_NO_HOLD,) * len(entries)
        if entries:
            yield _Group(
                member.level, entries, order.shielded, base, published, cycle, holds
            )

    def _section(self, file_path: Path, steps: tuple[Step, ...]) -> SectionOrder | None:
        """Return what the files above the marker of an intercept pass down.

        `None` when the `steps` of the intercept hold all of it. The files over the
        section and the target alike lead both orders, so the shared steps match.
        """
        rule = intercepts.rule_for(file_path)
        if rule is None:
            return None
        files = lineage(file_path).above
        if not files:
            return None
        pages = (LinePage(path, -1, LineRole.INHERITED) for path in files)
        groups = [found for member in pages for found in self._group(member)]
        above = _inherited_steps(groups)
        pairs = zip(steps, above, strict=False)
        shared = sum(takewhile(bool, (own.func is held.func for own, held in pairs)))
        if shared == len(above):
            return None
        order = RunOrder.of(above, [found.cycle for found in groups])
        place = HostSection.over(files[-1], rule.target_file)
        return SectionOrder(place, order, shared)
