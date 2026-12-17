"""The ancestor chain of a page, its memo, and the static and request-time folds."""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any, Final, NamedTuple, override

from next.conf.settings import fail_loudly
from next.deps.context import ResolutionContext
from next.deps.resolver import current_resolver
from next.deps.scope import bridged_scope
from next.diagnostics import FailureLog, exception_text, type_name
from next.grammar import is_intercept_name, is_route_group, strip_route_groups
from next.intercept import intercepts
from next.introspect import callable_name, is_coroutine_callable
from next.pages.errors import PageMetadataConflictError, PageMetadataShapeError
from next.pages.lineage import lineage
from next.pages.loaders import AncestorStamps, load_page_module, page_tree_depth
from next.pages.paths import page_path_info

from .fold import (
    EMPTY_STATE,
    FoldState,
    finish,
    fold_segment,
    fold_segments,
    merge_segments,
    trace_origins,
)
from .markers import REFUSED_ROBOTS, Metadata, Segment, refused_robots
from .normalize import normalize_metadata
from .scope import (
    SITE_SOURCE,
    contain_site_refusal,
    site_name_source,
    site_segment,
    site_tier,
)


if TYPE_CHECKING:
    import types
    from collections.abc import Callable, Iterable, Mapping, MutableMapping
    from pathlib import Path

    from django.http import HttpRequest

    from next.diagnostics import Guard
    from next.pages.lineage import Lineage

    from .registry import PageMetadataEntry, PageMetadataRegistry


_failures: Final = FailureLog(logging.getLogger(__name__))

type ChainRefusal = PageMetadataShapeError | PageMetadataConflictError
_REFUSALS: Final = (PageMetadataShapeError, PageMetadataConflictError)
_EVERY: Final = (Exception,)


class MetadataDeclaration(NamedTuple):
    """What one `page.py` declares, the dict form or the registered callable."""

    raw: object | None
    entry: PageMetadataEntry | None


def declared_metadata(
    registry: PageMetadataRegistry, file_path: Path
) -> MetadataDeclaration:
    """Return what the `page.py` at `file_path` declares, loading it on demand."""
    module, _error = load_page_module(file_path)
    return _declaration(registry, file_path, module)


def _declaration(
    registry: PageMetadataRegistry, file_path: Path, module: types.ModuleType | None
) -> MetadataDeclaration:
    """Return what `module`, the load of the `page.py` at `file_path`, declares."""
    raw = None if module is None else getattr(module, "metadata", None)
    return MetadataDeclaration(raw, registry.entry(file_path))


@dataclass(frozen=True, slots=True)
class ChainSource:
    """One `page.py` of the chain, as a segment or as the callable that yields one.

    A callable source carries an empty segment.
    """

    file_path: Path
    segment: Segment
    func: Callable[..., Any] | None = None


@dataclass(frozen=True, slots=True)
class ChainEntry:
    """The memoised chain of one page with the stamps that validate it.

    A request folds `tail` over `prefix`, and a refused chain carries its `refusal`.
    """

    ancestors: AncestorStamps
    registry_stamps: tuple[int | None, ...]
    registry_version: int
    table_version: int
    site: Segment
    sources: tuple[ChainSource, ...]
    prefix: FoldState
    tail: tuple[ChainSource, ...]
    static: Metadata
    folded: Metadata | None
    trail: str | None = ""
    refusal: ChainRefusal | None = None

    @property
    def paths(self) -> tuple[Path, ...]:
        """Return the `page.py` paths of the chain, root first."""
        return self.ancestors.paths


class StaticMetadata(NamedTuple):
    """The metadata of a page readable without a request, and whether it was refused."""

    metadata: Metadata
    refused: bool


class _Walk(NamedTuple):
    """The modules of the line one build reads, with the stamps taken before reading.

    `target` names the page an intercept serves over, whose callable runs as its own.
    """

    ancestors: AncestorStamps
    modules: tuple[types.ModuleType | None, ...]
    registry_version: int
    registry_stamps: tuple[int | None, ...]
    table_version: int
    target: Path | None


def _tree_line(file_path: Path, line: Lineage) -> tuple[Path, ...]:
    """Return the `page.py` files of `line` inside the page tree, root first.

    The target of an intercept heads the line, so its depth in the tree makes the cut.
    """
    head = file_path if line.target is None else line.target
    above = len(page_path_info(head).ancestors) - page_tree_depth(head.parent)
    return tuple(member.file for member in line.pages[max(above, 0) :])


def _begin(registry: PageMetadataRegistry, file_path: Path) -> _Walk:
    """Load the line of `file_path` and stamp the loads, the registry and the table."""
    table_version = intercepts.version
    line = lineage(file_path)
    ancestors, modules = AncestorStamps.of(_tree_line(file_path, line)).loaded()
    registry_version = registry.version
    return _Walk(
        ancestors,
        modules,
        registry_version,
        registry.stamps(ancestors.paths),
        table_version,
        line.target,
    )


def _page_source(
    registry: PageMetadataRegistry,
    ancestor: Path,
    module: types.ModuleType | None,
    trail: str | None,
    *,
    own: bool,
) -> ChainSource | None:
    """Return what the load of the `page.py` at `ancestor` adds to the chain.

    A callable joins when the page owns it, else only under `inherit=True`.
    """
    raw, entry = _declaration(registry, ancestor, module)
    if raw is not None:
        if entry is not None:
            raise PageMetadataConflictError(ancestor)
        segment = normalize_metadata(raw, source=str(ancestor))
        return ChainSource(ancestor, replace(segment, trail=trail))
    if entry is not None and (entry.inherit or own):
        return ChainSource(ancestor, Segment(str(ancestor), trail=trail), entry.func)
    return None


def _trail(directory: Path, root: Path) -> str | None:
    """Return the URL trail of `directory` below the tree `root`, empty for the root.

    A group and all inside an intercept serve no URL of their own, so give no crumb.
    """
    if directory == root:
        return ""
    if is_route_group(directory.name):
        return None
    raw = directory.relative_to(root).as_posix()
    if "(" not in raw:
        return raw
    if any(is_intercept_name(segment) for segment in raw.split("/")):
        return None
    return strip_route_groups(raw)


def _build_chain(
    registry: PageMetadataRegistry, file_path: Path, site: Segment, walk: _Walk
) -> ChainEntry:
    """Fold what each ancestor of `walk` declares, root first, over the `site` segment.

    The entry records the stamps of the folded loads. A refused declaration raises.
    """
    paths = walk.ancestors.paths
    root = paths[0].parent
    owners = (file_path, walk.target)
    sources: list[ChainSource] = []
    trail: str | None = ""
    for ancestor, module in zip(paths, walk.modules, strict=True):
        trail = _trail(ancestor.parent, root)
        found = _page_source(registry, ancestor, module, trail, own=ancestor in owners)
        if found is not None:
            sources.append(found)
    split = next(
        (index for index, source in enumerate(sources) if source.func is not None),
        len(sources),
    )
    prefix = fold_segments((site, *(source.segment for source in sources[:split])))
    state = fold_segments((source.segment for source in sources[split:]), prefix)
    static = finish(state)
    tail = tuple(sources[split:])
    return ChainEntry(
        ancestors=walk.ancestors,
        registry_stamps=walk.registry_stamps,
        registry_version=walk.registry_version,
        table_version=walk.table_version,
        site=site,
        sources=tuple(sources),
        prefix=prefix,
        tail=tail,
        static=static,
        folded=None if tail else static,
        trail=trail,
    )


def _refused_entry(site: Segment, walk: _Walk, refusal: ChainRefusal) -> ChainEntry:
    """Return the entry of a refused chain, the site defaults under `REFUSED_ROBOTS`."""
    prefix = fold_segments((site,))
    folded = finish(prefix)
    static = replace(folded, robots=refused_robots(folded.robots))
    return ChainEntry(
        ancestors=walk.ancestors,
        registry_stamps=walk.registry_stamps,
        registry_version=walk.registry_version,
        table_version=walk.table_version,
        site=site,
        sources=(),
        prefix=prefix,
        tail=(),
        static=static,
        folded=static,
        refusal=refusal,
    )


def _revalidated(
    entry: ChainEntry, registry: PageMetadataRegistry, site: Segment
) -> ChainEntry | None:
    """Return `entry` while its sources are unchanged, `None` once one changed."""
    if entry.site is not site or entry.table_version != intercepts.version:
        return None
    ancestors = entry.ancestors.revalidated()
    if ancestors is None:
        return None
    registry_version = registry.version
    if ancestors is entry.ancestors and entry.registry_version == registry_version:
        return entry
    # A callable re-registered under the same name and flag keeps its stamp.
    if registry.stamps(entry.paths) != entry.registry_stamps:
        return None
    return replace(entry, ancestors=ancestors, registry_version=registry_version)


def _memoised_entry(registry: PageMetadataRegistry, file_path: Path) -> ChainEntry:
    """Return the memoised chain of `file_path`, rebuilt once a source changed.

    A refused chain is memoised as an entry that carries its refusal.
    """
    site = site_segment()
    stored = registry.chain(file_path)
    entry = None if stored is None else _revalidated(stored, registry, site)
    if entry is None:
        walk = _begin(registry, file_path)
        try:
            entry = _build_chain(registry, file_path, site, walk)
        except _REFUSALS as exc:
            entry = _refused_entry(site, walk, exc)
    if entry is not stored:
        registry.remember(file_path, entry)
    return entry


def chain_entry(registry: PageMetadataRegistry, file_path: Path) -> ChainEntry:
    """Return the memoised chain of `file_path`, raising when the schema refuses it.

    A refused chain is walked again, as a re-raised instance grows its traceback.
    """
    entry = _memoised_entry(registry, file_path)
    if entry.refusal is None:
        return entry
    return _build_chain(registry, file_path, entry.site, _begin(registry, file_path))


def contained_chain(registry: PageMetadataRegistry, file_path: Path) -> ChainEntry:
    """Return the memoised chain of `file_path` for a response, containing a refusal.

    A refusal raises under `DEBUG` or `STRICT_LOADING`, else it degrades the render.
    """
    entry = _memoised_entry(registry, file_path)
    refusal = entry.refusal
    if refusal is not None:
        _contain_refusal(registry, file_path, refusal)
    contain_site_refusal()
    return entry


def _contain_refusal(
    registry: PageMetadataRegistry, file_path: Path, refusal: ChainRefusal
) -> None:
    """Report the memoised `refusal` of the chain of `file_path` through a guard."""
    with _failures.guard(
        file_path,
        "The metadata chain of %s is refused (%s), so the page renders the site "
        "defaults under noindex. Run manage.py check to see what to fix.",
        file_path,
        catch=_REFUSALS,
        detail=exception_text,
    ):
        if fail_loudly():
            chain_entry(registry, file_path)
        raise _fresh(refusal)


def _fresh(refusal: ChainRefusal) -> ChainRefusal:
    """Return a copy of `refusal` with no traceback, so no two raises share state.

    The memoised instance is never raised, as concurrent raises rewrite its traceback.
    """
    fresh = type(refusal).__new__(type(refusal), *refusal.args)
    vars(fresh).update(vars(refusal))
    notes = vars(refusal).get("__notes__")
    if notes is not None:
        fresh.__notes__ = list(notes)
    fresh.__cause__ = refusal.__cause__
    return fresh


def static_metadata(registry: PageMetadataRegistry, file_path: Path) -> StaticMetadata:
    """Return the metadata of `file_path` readable without a request, contained.

    It reads as refused when the chain or the `DEFAULTS` tier above it is refused.
    """
    entry = contained_chain(registry, file_path)
    refused = entry.refusal is not None or site_tier().refusal is not None
    return StaticMetadata(entry.static, refused)


def _callable_guard(source: ChainSource, source_name: str, *, contain: bool) -> Guard:
    """Return the guard a metadata callable runs under, containing it with `contain`."""
    return _failures.guard(
        source.file_path,
        "The @page.metadata callable %s raised %s, so the page renders without "
        "what it returns. Fix the callable, or raise Http404 for a missing object.",
        source_name,
        catch=_EVERY if contain else (),
        detail=type_name,
    )


def _fold_tail(
    prefix: FoldState,
    tail: Iterable[ChainSource],
    *,
    request: HttpRequest | None,
    url_kwargs: Mapping[str, object],
    dep_cache: dict[str, Any],
    context_data: MutableMapping[str, object],
    contain: bool,
) -> FoldState:
    """Fold `tail` over `prefix`, each callable resolved against the render context.

    With `contain`, a callable that raises or returns a refused shape is left out.
    """
    state = prefix
    active = current_resolver()
    for source in tail:
        func = source.func
        if func is None:
            state = fold_segment(state, source.segment)
            continue
        source_name = f"{callable_name(func)} in {source.file_path}"
        guard = _callable_guard(source, source_name, contain=contain)
        with guard:
            resolved = active.resolve_dependencies(
                func,
                request=request,
                _cache=dep_cache,
                _stack=[],
                _context_data=context_data,
                **url_kwargs,
            )
            segment = normalize_metadata(func(**resolved), source=source_name)
        if guard.failed:
            continue
        state = fold_segment(state, replace(segment, trail=source.segment.trail))
    return state


async def _afold_tail(
    prefix: FoldState,
    tail: Iterable[ChainSource],
    *,
    request: HttpRequest | None,
    url_kwargs: Mapping[str, object],
    dep_cache: dict[str, Any],
    context_data: MutableMapping[str, object],
    contain: bool,
) -> FoldState:
    """Fold `tail` over `prefix` as `_fold_tail` does, awaiting each callable."""
    state = prefix
    active = current_resolver()
    context = ResolutionContext.for_page(request, url_kwargs, dep_cache, context_data)
    for source in tail:
        func = source.func
        if func is None:
            state = fold_segment(state, source.segment)
            continue
        source_name = f"{callable_name(func)} in {source.file_path}"
        guard = _callable_guard(source, source_name, contain=contain)
        with guard:
            value = await active.acall(func, replace(context, stack=[]))
            segment = normalize_metadata(value, source=source_name)
        if guard.failed:
            continue
        state = fold_segment(state, replace(segment, trail=source.segment.trail))
    return state


def _overlaid(
    entry: ChainEntry, file_path: Path, overlay: Segment
) -> tuple[ChainSource, ...]:
    """Put `overlay` in the place of the page's own source, over its own dict."""
    sources = entry.sources
    rest = tuple(source for source in sources if source.file_path != file_path)
    own = sources[-1] if len(rest) < len(sources) else None
    segment = replace(overlay, trail=entry.trail)
    if own is not None and own.func is None:
        segment = merge_segments(own.segment, segment)
    return (*rest, ChainSource(file_path, segment))


def fold_chain(
    registry: PageMetadataRegistry,
    file_path: Path,
    *,
    dep_cache: dict[str, Any],
    overlay: Segment | None = None,
    request: HttpRequest | None = None,
    url_kwargs: Mapping[str, object] | None = None,
    context_data: Callable[[], MutableMapping[str, object]] | None = None,
) -> Metadata:
    """Fold the chain of `file_path`, `overlay` standing as the page's own segment.

    The overlay merges over the page's own dict, and a failing callable raises.
    An async callable folds through the bridge, so a sync caller still gets its keys.
    """
    entry = chain_entry(registry, file_path)
    if overlay is None:
        if entry.folded is not None:
            return entry.folded
        start, sources = entry.prefix, entry.tail
    else:
        start = fold_segment(EMPTY_STATE, entry.site)
        sources = _overlaid(entry, file_path, overlay)
    dynamic = any(source.func is not None for source in sources)
    context = context_data() if dynamic and context_data is not None else {}
    if any(is_coroutine_callable(source.func) for source in sources):
        state = bridged_scope(
            dep_cache,
            partial(
                _afold_tail,
                start,
                tuple(sources),
                request=request,
                url_kwargs=url_kwargs or {},
                dep_cache=dep_cache,
                context_data=context,
                contain=False,
            ),
        )
        return finish(state)
    state = _fold_tail(
        start,
        sources,
        request=request,
        url_kwargs=url_kwargs or {},
        dep_cache=dep_cache,
        context_data=context,
        contain=False,
    )
    return finish(state)


class MetadataOrigin(NamedTuple):
    """One folded key path and the source that set it."""

    key: str
    source: str


def metadata_origins(entry: ChainEntry) -> tuple[MetadataOrigin, ...]:
    """Name the source of every key the static fold sets, then each callable.

    A callable returns its keys only per request, so it is listed under `*`.
    """
    segments = (entry.site, *(source.segment for source in entry.sources))
    traced = trace_origins(segments)
    if traced.get("site_name") == SITE_SOURCE:
        traced["site_name"] = site_name_source()
    origins = [MetadataOrigin(key, source) for key, source in sorted(traced.items())]
    origins.extend(
        MetadataOrigin("*", f"{callable_name(source.func)} in {source.file_path}")
        for source in entry.sources
        if source.func is not None
    )
    return tuple(origins)


class MetadataThunk:
    """The deferred metadata fold of one render, handed its context on each read.

    It keeps no reference to the context, which carries the thunk itself.
    """

    __slots__ = ("dep_cache", "file_path", "registry", "request", "url_kwargs")

    def __init__(
        self,
        registry: PageMetadataRegistry,
        file_path: Path,
        request: HttpRequest | None,
        url_kwargs: Mapping[str, object],
        dep_cache: dict[str, Any],
    ) -> None:
        """Hold what the fold needs without doing any of it yet."""
        self.registry = registry
        self.file_path = file_path
        self.request = request
        self.url_kwargs = url_kwargs
        self.dep_cache = dep_cache

    def folded(self) -> Metadata | None:
        """Return the fold of a chain without callables, `None` when one must run.

        A chain the schema refuses folds as `contained_chain` describes.
        """
        return contained_chain(self.registry, self.file_path).folded

    def fold(self, context_data: MutableMapping[str, object]) -> Metadata:
        """Fold the chain of the render, its callables reading `context_data`.

        A callable that fails is left out, and the rest of the chain still renders.
        """
        entry = contained_chain(self.registry, self.file_path)
        if entry.folded is not None:
            return entry.folded
        state = _fold_tail(
            entry.prefix,
            entry.tail,
            request=self.request,
            url_kwargs=self.url_kwargs,
            dep_cache=self.dep_cache,
            context_data=context_data,
            contain=True,
        )
        return finish(state)

    async def afold(
        self, entry: ChainEntry, context_data: MutableMapping[str, object]
    ) -> Metadata:
        """Fold `entry`, the contained chain of the render, awaiting its callables.

        A callable that fails is left out, as `fold` leaves it out.
        """
        if entry.folded is not None:
            return entry.folded
        state = await _afold_tail(
            entry.prefix,
            entry.tail,
            request=self.request,
            url_kwargs=self.url_kwargs,
            dep_cache=self.dep_cache,
            context_data=context_data,
            contain=True,
        )
        return finish(state)


class FoldedMetadata(MetadataThunk):
    """A metadata thunk whose chain the async path folded before the template render."""

    __slots__ = ("metadata",)

    def __init__(self, thunk: MetadataThunk, metadata: Metadata) -> None:
        """Hold the fold beside what `thunk` holds."""
        super().__init__(
            thunk.registry,
            thunk.file_path,
            thunk.request,
            thunk.url_kwargs,
            thunk.dep_cache,
        )
        self.metadata = metadata

    @override
    def folded(self) -> Metadata:
        """Return the fold made ahead of the render."""
        return self.metadata


__all__ = [
    "REFUSED_ROBOTS",
    "ChainEntry",
    "ChainRefusal",
    "ChainSource",
    "FoldedMetadata",
    "MetadataDeclaration",
    "MetadataOrigin",
    "MetadataThunk",
    "StaticMetadata",
    "chain_entry",
    "contained_chain",
    "declared_metadata",
    "fold_chain",
    "metadata_origins",
    "static_metadata",
]
