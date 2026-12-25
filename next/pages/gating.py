"""What an admission asks of a page context, and how a `loading.djx` splits the rest."""

from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass, replace
from enum import Enum, auto
from functools import partial
from typing import TYPE_CHECKING, Any, Final, cast

from django.conf import settings

from next.caches import PageCache
from next.deps.context import ResolutionContext
from next.deps.introspect import cached_signature, cached_type_hints, prepared_parameter
from next.deps.providers import ParameterProvider
from next.deps.reads import Analysis, CallableReads
from next.deps.resolver import current_resolver
from next.deps.scope import bridged_scope
from next.introspect import HINT_ERRORS, callable_name

from .graph import Blame, Phase, arun_phase, closure, merged, refuse_cycle, run_phase
from .graph.merge import Merge


if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping
    from pathlib import Path

    from django.http import HttpRequest

    from next.deps.resolver import DependencyResolver
    from next.serializers import JsonSerializer

    from .context import ContextResult
    from .graph import ContextGraph, Step
    from .loaders import BoundaryChain, PageBoundary


logger = logging.getLogger(__name__)

GATE_KEY: Final = "_next_page_gate"
"""Context key of the `ShellGate` a gated shell hands its page boundary jobs."""

SLOW_SHELL: Final = 0.2
"""Seconds past which a `DEBUG` shell of a deferred page names its slowest callable."""


@dataclass(frozen=True, slots=True)
class Split:
    """The steps the shell runs and those each page boundary job runs, by `loading.djx`.

    `guards`, `pulled` and `promoted` name the gated steps the shell took, and why.
    """

    shell: frozenset[int]
    jobs: tuple[tuple[Path, frozenset[int]], ...]
    guards: tuple[int, ...] = ()
    pulled: tuple[tuple[int, str], ...] = ()
    promoted: tuple[int, ...] = ()

    def job(self, loading: Path) -> frozenset[int]:
        """Return the steps the job of the `loading.djx` at `loading` runs."""
        return next((steps for source, steps in self.jobs if source == loading), _NONE)


_NONE: Final[frozenset[int]] = frozenset()


class _Moved(Enum):
    """The value no shell key holds, so a key the shell lacks counts as moved."""

    TOKEN = auto()


_MOVED: Final = _Moved.TOKEN


@dataclass(frozen=True, slots=True)
class SplitPlan:
    """The split of one page's context graph across its deferred page boundaries.

    `levels` holds the directory each step feeds, `-1` for the page's own body.
    """

    graph: ContextGraph
    levels: tuple[int, ...]
    deferred: tuple[PageBoundary, ...]
    split: Split
    inherited: tuple[int, ...] = ()

    def awaits(self, steps: Iterable[int]) -> bool:
        """Return whether one of `steps` is an async callable."""
        graph = self.graph
        return any(graph.steps[index].is_async for index in steps)

    def gated(self) -> dict[str, tuple[int, ...]]:
        """Return each key only gated steps provide, with the steps providing it."""
        provided: dict[str, list[int]] = {}
        for index, step in enumerate(self.graph.steps):
            if step.key is not None:
                provided.setdefault(step.key, []).append(index)
        shell = self.split.shell
        return {
            key: tuple(steps)
            for key, steps in provided.items()
            if not any(index in shell for index in steps)
        }

    def failed_level(self, blamed: Blame) -> int:
        """Return the directory of the group `blamed` names, `-1` for the page's own."""
        return blamed.level(self.inherited)


def _owner(level: int, deferred: tuple[PageBoundary, ...]) -> Path | None:
    """Return the `loading.djx` whose job runs a step of `level`, `None` for the shell.

    It is the innermost boundary above the directory of the step.
    """
    return next((found.loading for found in deferred if found.level > level), None)


def _level(step: Step, inherited: tuple[int, ...]) -> int:
    """Return the directory a step feeds, its own layout for an inheritable one.

    An own `inherit_context` callable feeds the layout of the page's directory first.
    """
    if step.group >= 0:
        return inherited[step.group]
    return 0 if step.inherits else -1


def step_levels(graph: ContextGraph, inherited: tuple[int, ...]) -> tuple[int, ...]:
    """Return the directory each step of `graph` feeds, `-1` for the page's own body."""
    return tuple(_level(step, inherited) for step in graph.steps)


def _claimants(
    param: inspect.Parameter, providers: Iterable[ParameterProvider]
) -> Iterable[ParameterProvider]:
    """Yield the providers that may fill `param`, up to the one that claims it."""
    for provider in providers:
        verdict = provider.static_can_handle(param)
        if verdict is False:
            continue
        yield provider
        if verdict is True:
            return


type _Found = tuple[ParameterProvider, inspect.Parameter, CallableReads]
type _Fill = tuple[ParameterProvider, inspect.Parameter]
type _Rows = tuple[tuple[int, tuple[_Fill, ...]], ...]


def _fills(
    func: Callable[..., object],
    resolver: DependencyResolver,
    analysis: Analysis,
    seen: set[int],
) -> Iterator[_Found]:
    """Yield each parameter of `func` a provider fills by contract, with what it reads.

    A `DObject` row answers 404, as a parameter or behind a dependency one reaches.
    """
    if id(func) in seen:
        return
    seen.add(id(func))
    try:
        signature = cached_signature(func)
    except (ValueError, TypeError):
        return
    try:
        hints = cached_type_hints(func)
    except HINT_ERRORS:
        hints = {}
    for name, raw in signature.parameters.items():
        if resolver.skips(raw):
            continue
        param, _fallback = prepared_parameter(name, raw, hints)
        for provider in _claimants(param, resolver.providers):
            answers = getattr(provider, "static_answers", None)
            if answers is not None and answers(param) is True:
                yield provider, param, analysis.parameter_reads(param, frozenset())
                break
            reach = getattr(provider, "static_reach", None)
            for _key, target in () if reach is None else reach(param):
                yield from _fills(target, resolver, analysis, seen)


def _parents(steps: tuple[Step, ...], index: int, reads: CallableReads) -> set[int]:
    """Return the steps before `index` that may write a key `reads` names."""
    if not (reads.every or reads.keys):
        return set()
    return {
        earlier
        for earlier, step in enumerate(steps[:index])
        if reads.every or step.key is None or step.key in reads.keys
    }


def _prefix(last: int) -> frozenset[int]:
    """Return every step up to `last`, what a sequential run has run before it ends."""
    return frozenset(range(last + 1))


@dataclass(frozen=True, slots=True)
class Guards:
    """What an admission asks of a page context, the steps it runs and rows it loads.

    `rows` holds each step left to the render with the parameters filled by contract.
    """

    steps: frozenset[int]
    rows: _Rows

    @property
    def asks(self) -> bool:
        """Return whether an admission runs a step or loads a row."""
        return bool(self.steps or self.rows)


def plan_admission(graph: ContextGraph) -> Guards:
    """Return the guard steps of `graph` with what they read, and the rows of the rest.

    A step whose key a row reads, as a parent, runs with the guard steps.
    """
    resolver = current_resolver()
    analysis = Analysis(resolver)
    steps = graph.steps
    start = {index for index, step in enumerate(steps) if step.guard}
    rows: list[tuple[int, tuple[_Fill, ...]]] = []
    for index, step in enumerate(steps):
        found = tuple(_fills(step.func, resolver, analysis, set()))
        if found:
            rows.append((index, tuple((held, param) for held, param, _ in found)))
            for _provider, _param, reads in found:
                start |= _parents(steps, index, reads)
    ran = closure(graph, frozenset(start)) if start else _NONE
    return Guards(ran, tuple(row for row in rows if row[0] not in ran))


_GUARDS: PageCache[Path, tuple[ContextGraph, Guards]] = PageCache(depends=())


def page_guards(graph: ContextGraph, file_path: Path) -> Guards:
    """Return what an admission asks of the page `graph` serves, read once a graph."""
    held = _GUARDS.get(file_path)
    if held is None or held[0] is not graph:
        held = _GUARDS[file_path] = (graph, plan_admission(graph))
    return held[1]


class _Loaded(Enum):
    """The value a keyed step stands in with once its rows load, its body unrun."""

    TOKEN = auto()


def _load_rows(
    graph: ContextGraph,
    file_path: Path,
    guards: Guards,
    taken: Mapping[int, object],
    base: ResolutionContext,
) -> None:
    """Fill the row parameters of each step over the context it reads in a render.

    A loaded keyed step stands in its key, so a later step it shadows loads nothing.
    """
    rows = dict(guards.rows)
    merge = Merge(graph, file_path)
    for index, step in enumerate(graph.steps):
        if index in taken:
            merge.add(index, taken[index])
            continue
        fills = rows.get(index)
        if fills is None:
            continue
        view = merge.reads(index)
        if view is None:
            continue
        context = ResolutionContext(
            base.request, None, base.url_kwargs, view, base.cache
        )
        for provider, param in fills:
            if provider.can_handle(param, context):
                provider.resolve(param, context)
        if step.key is not None:
            merge.add(index, _Loaded.TOKEN)


def run_guards(
    graph: ContextGraph,
    file_path: Path,
    request: HttpRequest,
    url_kwargs: Mapping[str, object],
    dep_cache: dict[str, Any],
) -> Mapping[int, object]:
    """Run the guard steps of a page, then load the rows of the steps they left.

    A guard raises as in a page render, a response as `GuardAnswer`, a hidden row 404.
    """
    refuse_cycle(graph)
    guards = page_guards(graph, file_path)
    taken = (
        _run_guard_steps(graph, file_path, guards.steps, request, url_kwargs, dep_cache)
        if guards.steps
        else {}
    )
    if guards.rows:
        base = ResolutionContext.for_page(request, url_kwargs, dep_cache)
        _load_rows(graph, file_path, guards, taken, base)
    return taken


def _run_guard_steps(
    graph: ContextGraph,
    file_path: Path,
    steps: frozenset[int],
    request: HttpRequest,
    url_kwargs: Mapping[str, object],
    dep_cache: dict[str, Any],
) -> Mapping[int, object]:
    """Run `steps` alone and return what each returned, through the bridge if async."""
    phase = Phase(steps, {}, admits=True)
    if any(graph.steps[index].is_async for index in steps):
        return bridged_scope(
            dep_cache,
            partial(
                arun_phase,
                graph,
                file_path,
                phase,
                request=request,
                url_kwargs=url_kwargs,
                dep_cache=dep_cache,
            ),
        )
    return run_phase(
        graph,
        file_path,
        phase,
        request=request,
        url_kwargs=url_kwargs,
        dep_cache=dep_cache,
    )


def _pulled(
    graph: ContextGraph, metadata: frozenset[str], shell: set[int]
) -> list[tuple[int, str]]:
    """Return the gated steps the metadata reads, a keyless one where no key provides.

    A keyless result is positional, so the shell takes every step before it too.
    """
    steps = graph.steps
    pulled: list[tuple[int, str]] = []
    for key in sorted(metadata):
        keyed = [index for index, step in enumerate(steps) if step.key == key]
        if keyed:
            gated = [index for index in keyed if index not in shell]
            pulled.extend((index, key) for index in gated)
            shell |= closure(graph, frozenset(gated))
            continue
        keyless = [
            index
            for index, step in enumerate(steps)
            if step.key is None and index not in shell
        ]
        if keyless:
            pulled.extend((index, key) for index in keyless)
            shell |= _prefix(keyless[-1])
    return pulled


def plan_gating(
    graph: ContextGraph,
    inherited: tuple[int, ...],
    deferred: tuple[PageBoundary, ...],
    metadata: frozenset[str],
    file_path: Path,
) -> SplitPlan:
    """Split `graph` between the shell and the jobs of `deferred`, nearest first.

    A guard moves to the shell with every step before it, as a run without gating has.
    """
    levels = step_levels(graph, inherited)
    owners = tuple(_owner(level, deferred) for level in levels)
    shell = {index for index, owner in enumerate(owners) if owner is None}
    gated = frozenset(range(len(owners))) - shell
    steps = graph.steps
    guards = tuple(index for index in sorted(gated) if steps[index].guard)
    if guards:
        shell |= _prefix(guards[-1])
    pulled = _pulled(graph, metadata, shell)
    jobs: list[tuple[Path, frozenset[int]]] = []
    for found in deferred:
        loading = cast("Path", found.loading)
        owned = (index for index, owner in enumerate(owners) if owner == loading)
        jobs.append((loading, frozenset(owned) - shell))
    promoted = tuple(sorted(gated & shell))
    split = Split(frozenset(shell), tuple(jobs), guards, tuple(pulled), promoted)
    if settings.DEBUG:
        _note_promoted(graph, split, file_path)
    return SplitPlan(graph, levels, deferred, split, inherited)


def _note_promoted(graph: ContextGraph, split: Split, file_path: Path) -> None:
    """Log at `DEBUG` each gated callable the shell runs, and why."""
    steps = graph.steps
    for index in split.guards:
        logger.debug(
            "The @context callable %r of %s is declared guard=True, so it runs "
            "before the shell of its deferred page boundary.",
            callable_name(steps[index].func),
            file_path,
        )
    for index, key in split.pulled:
        logger.debug(
            "The @context callable %r of %s provides %r, which page metadata reads, "
            "so it runs before the shell of its deferred page boundary.",
            callable_name(steps[index].func),
            file_path,
            key,
        )
    if split.promoted:
        logger.debug(
            "The shell of %s runs the gated @context callables %s, a guard or the "
            "page metadata needing them or every callable before them.",
            file_path,
            ", ".join(
                repr(callable_name(steps[index].func)) for index in split.promoted
            ),
        )


def note_slow(
    plan: SplitPlan,
    file_path: Path,
    timings: Mapping[int, float] | None,
    elapsed: float,
) -> None:
    """Log at `DEBUG` the slowest callable of a shell that took past `SLOW_SHELL`."""
    if timings is None or not timings or elapsed <= SLOW_SHELL:
        return
    index = max(timings, key=timings.__getitem__)
    level = plan.levels[index]
    own = any(found.level == level for found in plan.deferred)
    logger.debug(
        "The shell of %s took %.0f ms, %.0f ms of it in the @context callable %r, "
        "which %s.",
        file_path,
        elapsed * 1000,
        timings[index] * 1000,
        callable_name(plan.graph.steps[index].func),
        "belongs to the directory of a loading.djx, so its layout is not deferred, "
        "move the slow work into the page or a component"
        if own
        else "sits above every loading.djx",
    )


@dataclass(frozen=True, slots=True)
class Advanced:
    """What one page boundary job adds to its context, and the values it publishes."""

    layer: dict[str, object]
    published: dict[str, object]
    serializers: Mapping[str, JsonSerializer]


@dataclass(frozen=True, slots=True)
class ShellGate:
    """The gated callables of one page render, with the results the earlier parts took.

    `merged` is what they merge into, `kept` the processor keys a job never sets.
    """

    plan: SplitPlan
    chain: BoundaryChain
    file_path: Path
    request: HttpRequest | None
    url_kwargs: Mapping[str, object]
    dep_cache: dict[str, Any]
    results: Mapping[int, object]
    merged: ContextResult
    kept: frozenset[str]

    def level(self, loading: Path) -> int | None:
        """Return the directory level of the boundary of `loading`, `None` for none."""
        return next(
            (found.level for found in self.plan.deferred if found.loading == loading),
            None,
        )

    def inside(self, loading: Path, level: int) -> bool:
        """Return whether a directory `level` up sits inside the job of `loading`."""
        return any(
            found.level > level
            for found in self.plan.deferred
            if found.loading == loading
        )

    def blame(self, failed: Blame | None = None) -> Blame:
        """Return the inherited results the gate took, then what `failed` settled.

        A page boundary cuts its error UI context from it, as an inline render does.
        """
        held = Blame()
        steps = self.plan.graph.steps
        results = self.results
        for index in sorted(results):
            step = steps[index]
            if step.group >= 0:
                held.settle(step.group, step.key, results[index])
        if failed is not None:
            held.settled.extend(failed.settled)
        return held

    def advance(self, loading: Path) -> Advanced:
        """Run the steps the job of `loading` owns and return what they add.

        A key the job moved goes into its layer unless the shell tail sets it after.
        """
        selected = self.plan.split.job(loading)
        if not selected:
            return Advanced({}, {}, {})
        phase = Phase(selected, self.results)
        graph = self.plan.graph
        if self.plan.awaits(selected):
            taken = bridged_scope(
                self.dep_cache,
                partial(
                    arun_phase,
                    graph,
                    self.file_path,
                    phase,
                    request=self.request,
                    url_kwargs=self.url_kwargs,
                    dep_cache=self.dep_cache,
                ),
            )
        else:
            taken = run_phase(
                graph,
                self.file_path,
                phase,
                request=self.request,
                url_kwargs=self.url_kwargs,
                dep_cache=self.dep_cache,
            )
        results = {**self.results, **taken}
        before = self.merged
        after = merged(graph, self.file_path, results)
        held = before.context_data
        kept = self.kept
        layer: dict[str, object] = {
            key: value
            for key, value in after.context_data.items()
            if held.get(key, _MOVED) is not value and key not in kept
        }
        layer[GATE_KEY] = replace(self, results=results, merged=after)
        shown = before.js_context
        published = {
            key: value for key, value in after.js_context.items() if key not in shown
        }
        return Advanced(layer, published, after.js_context_serializers)


__all__ = [
    "GATE_KEY",
    "SLOW_SHELL",
    "Advanced",
    "Guards",
    "ShellGate",
    "Split",
    "SplitPlan",
    "note_slow",
    "page_guards",
    "plan_admission",
    "plan_gating",
    "run_guards",
    "step_levels",
]
