"""Standalone zone rendering over the page context its zones ask for."""

import functools
from dataclasses import dataclass, field
from time import perf_counter
from typing import TYPE_CHECKING, Any, Final, override

from next.assets.collector import default_placeholders
from next.boundaries.scope import keep_held
from next.caches import PageCache
from next.conf.settings import fail_loudly
from next.deps.providers import READS_EVERY, ContextReads
from next.deps.resolver import current_resolver
from next.diagnostics import degraded_status
from next.forms.rendering import lay_overrides, replaced_names
from next.intercept import intercepts
from next.pages.boundaries import Caught, boundary_scope
from next.pages.manager import defers, page
from next.pages.nodes import (
    PageBoundaryNode,
    contained_by,
    enclosing,
    error_reads,
    failed_by,
)
from next.pages.paths import page_template_path
from next.ports import render_deferred
from next.reads import NOTHING, Reading, Reads, Walk
from next.seeding import RenderContext, seed_collector
from next.stamps import all_fresh, snapshot
from next.utils import template_edits_watched

from .errors import UndeclaredReadError, UnknownZoneError
from .headers import partial_intent
from .layers import stash_layers
from .registry import zones_of
from .signals import zone_rendered
from .zone import render_zone_body


if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from pathlib import Path

    from django.http import HttpRequest
    from django.template import Template

    from next.assets import AssetCollector
    from next.components.manager import ComponentsManager
    from next.pages.loaders import BoundaryChain

    from .guards import Stamps
    from .registry import ZoneInfo


_NESTABLE_BATCH: Final = 2


@dataclass(frozen=True, slots=True)
class ZoneRenderResult:
    """Rendered zones plus the assets their bodies collected.

    `html` holds the wrapped element for morph or replace, `bodies` the bare body.
    A `failed` result holds the error UI of a page boundary, which only a morph places.
    `links` maps each paging link of the lists it renders to its list.
    """

    html: dict[str, str]
    bodies: dict[str, str]
    collector: "AssetCollector"
    context: dict[str, object] = field(default_factory=dict)
    failed: bool = False
    links: dict[str, str] = field(default_factory=dict)

    def url_assets(self) -> "Iterator[tuple[str, str]]":
        """Yield the (kind, url) pair of each collected asset that has a URL."""
        for slot in default_placeholders:
            for asset in self.collector.assets_in_slot(slot.name):
                if asset.url:
                    yield asset.kind, asset.url

    def inline_assets(self) -> "Iterator[tuple[str, str]]":
        """Yield the (kind, inline body) of each collected inline asset."""
        for slot in default_placeholders:
            for asset in self.collector.assets_in_slot(slot.name):
                if asset.inline is not None:
                    yield asset.kind, asset.inline

    def js_context_delta(self) -> dict[str, object]:
        """Return the zone js-context as wire-ready values for a context patch."""
        return self.collector.js_context_wire()


_ENCLOSING: PageCache[tuple["Template", str], tuple[PageBoundaryNode, ...]] = PageCache(
    depends=()
)
_READS: PageCache[
    tuple["Template", tuple[str, ...]], tuple[int, "Stamps", ContextReads]
] = PageCache(depends=())


def render_zone(
    page_path: "Path",
    zone_names: tuple[str, ...],
    request: "HttpRequest",
    url_kwargs: dict[str, object] | None = None,
    overrides: dict[str, object] | None = None,
    caught: Caught | None = None,
    *,
    dep_cache: dict[str, Any] | None = None,
) -> ZoneRenderResult:
    """Render the named zones of a page over the context their batch asks for.

    A list brings its paging links along, unless `request` asks for rows to merge. A
    batch of unknown names raises, and a zone of an intercept carries its skeleton.
    """
    template = page.composed_template_for(page_path)
    chain = page.composed_chain(page_path)
    zones = zones_of(template, page_path)
    try:
        rendered_names = _renderable_zone_names(zone_names, zones, request)
    except UnknownZoneError:
        if caught is None:
            raise
        raise caught.error from None
    stashed = intercepts.rule_for(page_path) is not None
    reads = _context_reads(
        template, page_path, rendered_names, zones, overrides, intercept=stashed
    )
    with boundary_scope(chain):
        if caught is not None:
            built: dict[str, object] | Caught = caught
        elif chain.errors:
            built = page.guarded_context(
                page_path,
                request,
                url_kwargs,
                dep_cache=dep_cache,
                chain=chain,
                reads=reads,
            )
        else:
            built = page.build_render_context(
                page_path, request, url_kwargs, dep_cache=dep_cache, reads=reads
            )
        if isinstance(built, Caught):
            return _failed_zones(
                page_path, template, zones, rendered_names, built, request, chain
            )
        if overrides:
            lay_overrides(built, overrides)
        built = _guarded(built, page_path, reads, rendered_names)
        return _rendered_zones(
            page_path, template, rendered_names, built, request, chain, stashed=stashed
        )


def render_plain_zones(
    page_path: "Path",
    template: "Template",
    zone_names: tuple[str, ...],
    request: "HttpRequest",
    url_kwargs: dict[str, object] | None,
    dep_cache: dict[str, Any],
) -> ZoneRenderResult:
    """Render the named zones of a page that has no boundary and defers nothing.

    `template` is its compiled template, which the caller already holds.
    """
    zones = zones_of(template, page_path)
    rendered_names = _renderable_zone_names(zone_names, zones, request)
    reads = _context_reads(template, page_path, rendered_names, zones, None)
    built = page.build_render_context(
        page_path, request, url_kwargs, dep_cache=dep_cache, reads=reads
    )
    built = _guarded(built, page_path, reads, rendered_names)
    return _rendered_zones(
        page_path, template, rendered_names, built, request, None, stashed=False
    )


def batch_reads(
    template: "Template",
    page_path: "Path",
    zone_names: tuple[str, ...],
    zones: "Mapping[str, ZoneInfo]",
    components: "ComponentsManager | None" = None,
) -> tuple[Reads, "Stamps"]:
    """Return what the named zones of a page read, with the files the read walked.

    A failure in a zone shows the `error.djx` of each page boundary enclosing it.
    """
    walk = Walk(components=components)
    reading = Reading(page_template_path(page_path), page_path, walk)
    found = NOTHING
    for name in zone_names:
        info = zones[name]
        found |= reading.nodelist(info.partial.nodelist) | Reads(info.options.reads)
        for node in _enclosing(template, info):
            found |= error_reads(node, reading)
    return found, frozenset((path, snapshot(path)) for path in reading.walk.files)


def _context_reads(
    template: "Template",
    page_path: "Path",
    zone_names: tuple[str, ...],
    zones: "Mapping[str, ZoneInfo]",
    overrides: "Mapping[str, object] | None",
    *,
    intercept: bool = False,
) -> ContextReads:
    """Return the context keys a batch reads, kept once per template and batch.

    A rebound dependency reads it again, as an edit of a file it walked does where edits
    are watched. An intercept adds what its metadata reads, an override drops its key.
    """
    key = (template, zone_names)
    kept = _READS.get(key)
    version = current_resolver().version
    if (
        kept is None
        or kept[0] != version
        or (kept[1] and template_edits_watched() and not all_fresh(kept[1]))
    ):
        found, stamps = batch_reads(template, page_path, zone_names, zones)
        read = READS_EVERY if found.every else ContextReads(keys=found.names)
        kept = _READS[key] = (version, stamps, read)
    held = kept[2]
    if held.every or not (intercept or overrides):
        return held
    keys = held.keys
    if intercept:
        metadata = page.metadata_reads(page_path)
        if metadata.every:
            return READS_EVERY
        keys |= metadata.keys
    if overrides:
        keys = keys.difference(replaced_names(overrides))
    return ContextReads(keys=keys)


def _guarded(
    context_data: dict[str, object],
    page_path: "Path",
    reads: ContextReads,
    zone_names: tuple[str, ...],
) -> dict[str, object]:
    """Return `context_data`, refusing a key the render left out under loud failures."""
    if not fail_loudly():
        return context_data
    left = page.contexts.unread(page_path, reads)
    return _Guarded(context_data, left, zone_names) if left else context_data


class _Guarded(dict[str, object]):
    """A zone render context refusing a miss on a key the render left out.

    Django looks a name up through `in`, so a read the zone did not declare surfaces.
    """

    __slots__ = ("_left", "_zones")

    def __init__(
        self,
        data: "Mapping[str, object]",
        left: "Mapping[str, str]",
        zones: tuple[str, ...],
    ) -> None:
        """Copy `data`, holding the keys left out and the zones of the render."""
        super().__init__(data)
        self._left = left
        self._zones = zones

    @override
    def __contains__(self, key: object) -> bool:
        """Return whether `key` is held, raising for a key the render left out."""
        if super().__contains__(key):
            return True
        if isinstance(key, str) and key in self._left:
            raise UndeclaredReadError(key, self._zones, self._left[key])
        return False


def _rendered_zones(
    page_path: "Path",
    template: "Template",
    names: tuple[str, ...],
    context_data: dict[str, object],
    request: "HttpRequest",
    chain: "BoundaryChain | None",
    *,
    stashed: bool,
) -> ZoneRenderResult:
    """Render each zone body, inside the page boundaries enclosing it.

    No `chain` stands for a plain page, which has no boundary and defers nothing. The
    zones of a batch share the callables, so none of them undoes what those wrote.
    """
    zones = zones_of(template, page_path)
    collector = seed_collector(page_path, context_data)
    django_context = RenderContext(context_data, request)

    listening = zone_rendered.has_listeners(ZoneRenderResult)
    deferred = chain is not None and defers(chain)
    errors = chain is not None and bool(chain.errors)
    if errors and len(names) > 1:
        keep_held()
    html: dict[str, str] = {}
    bodies: dict[str, str] = {}
    durations: dict[str, float] = {}
    shown: set[str] = set()
    for name in names:
        info = zones[name]
        start = perf_counter() if listening else 0.0
        nodes = _enclosing(template, info) if errors else ()
        around = (
            functools.partial(contained_by, nodes, django_context) if nodes else None
        )
        if deferred:
            around = functools.partial(_assembled, around, collector, request)
        body, wrapped = render_zone_body(
            info.partial,
            name,
            info.options,
            django_context,
            page_template=template,
            around=around,
            stashed=stashed,
        )
        if listening:
            durations[name] = (perf_counter() - start) * 1000
        # SafeString is a str, kept as-is to avoid copies on the hot path.
        held = set(shown)
        html[name] = stash_layers(wrapped, collector, request, shown)
        bodies[name] = stash_layers(body, collector, request, held)

    _emit_rendered(page_path, durations, request)
    return ZoneRenderResult(
        html=html,
        bodies=bodies,
        collector=collector,
        context=context_data,
        failed=errors and degraded_status() is not None,
        links=_links_among(names, zones),
    )


def _links_among(
    names: tuple[str, ...], zones: "Mapping[str, ZoneInfo]"
) -> dict[str, str]:
    """Return the list of each paging link of the lists a batch of `names` renders.

    A list inside a named zone starts over with it, so its links count as well.
    """
    return {
        link: name
        for outer in names
        for name in (outer, *sorted(zones[outer].nested))
        for link in zones[name].links
    }


def _assembled(
    around: "Callable[[Callable[[], str]], str] | None",
    collector: "AssetCollector",
    request: "HttpRequest",
    render: "Callable[[], str]",
) -> str:
    """Render one zone body inside `around`, its deferred calls run and settled in."""
    inner = render if around is None else functools.partial(around, render)
    return render_deferred(inner, collector=collector, request=request)


def _failed_zones(
    page_path: "Path",
    template: "Template",
    zones: "Mapping[str, ZoneInfo]",
    rendered_names: tuple[str, ...],
    caught: Caught,
    request: "HttpRequest",
    chain: "BoundaryChain",
) -> ZoneRenderResult:
    """Render the error UI of the boundary that caught into every zone of the batch.

    A zone outside that boundary has no error UI for it, so the failure goes to Django,
    while a paging link outside it stays as it is on the page.
    """
    source = caught.boundary.source
    links = _links_among(rendered_names, zones)
    outward: tuple[PageBoundaryNode, ...] = ()
    caught_names: list[str] = []
    for name in rendered_names:
        around = _outward(_enclosing(template, zones[name]), source)
        if around:
            outward = around
            caught_names.append(name)
        elif name not in links:
            raise caught.error
    context_data = page.caught_context(
        page_path, caught, request, {}, dep_cache=None, chain=chain
    )
    collector = seed_collector(page_path, context_data)
    django_context = RenderContext(context_data, request)
    shown = failed_by(outward, django_context, caught.error)
    html: dict[str, str] = {}
    bodies: dict[str, str] = {}
    for name in caught_names:
        info = zones[name]
        body, wrapped = render_zone_body(
            info.partial,
            info.name,
            info.options,
            django_context,
            around=functools.partial(_constant, shown),
        )
        html[name] = wrapped
        bodies[name] = body
    return ZoneRenderResult(
        html=html,
        bodies=bodies,
        collector=collector,
        context=context_data,
        failed=True,
        links=links,
    )


def _enclosing(template: "Template", info: "ZoneInfo") -> tuple[PageBoundaryNode, ...]:
    """Return the page boundaries around one zone of `template`, innermost first."""
    key = (template, info.name)
    held = _ENCLOSING.get(key)
    if held is None:
        held = enclosing(template.nodelist, info.partial.nodelist) or ()
        _ENCLOSING[key] = held
    return held


def _outward(
    nodes: tuple[PageBoundaryNode, ...], source: "Path"
) -> tuple[PageBoundaryNode, ...]:
    """Return `nodes` from the boundary of `source` outward, empty when none is it."""
    for index, node in enumerate(nodes):
        if node.source == source:
            return nodes[index:]
    return ()


def _constant(shown: str, _render: "Callable[[], str]") -> str:
    """Return the error UI already rendered, in place of the zone body."""
    return shown


def _renderable_zone_names(
    zone_names: tuple[str, ...], zones: "Mapping[str, ZoneInfo]", request: "HttpRequest"
) -> tuple[str, ...]:
    """Return the declared names of a batch in request order, then its paging links.

    An undeclared, bound or nested name drops out, and a batch left empty raises. Rows
    that join a list name the one link they bring, so they get no other.
    """
    declared = tuple(
        name
        for name in dict.fromkeys(zone_names)
        if (info := zones.get(name)) is not None and info.standalone
    )
    if zone_names and not declared:
        open_names = sorted(name for name, info in zones.items() if info.standalone)
        raise UnknownZoneError(zone_names[0], tuple(open_names))
    links = _links_among(declared, zones)
    if links and partial_intent(request).merge is None:
        open_links = (link for link in links if zones[link].standalone)
        declared = tuple(dict.fromkeys((*declared, *open_links)))
    if len(declared) < _NESTABLE_BATCH:
        return declared
    covered = frozenset[str]().union(*(zones[name].nested for name in declared))
    return tuple(name for name in declared if name not in covered)


def _emit_rendered(
    page_path: "Path", durations: "Mapping[str, float]", request: "HttpRequest"
) -> None:
    """Announce each rendered zone with the time its own body took to render."""
    for name, duration_ms in durations.items():
        zone_rendered.send(
            sender=ZoneRenderResult,
            zone_name=name,
            page_path=page_path,
            request=request,
            duration_ms=duration_ms,
        )


__all__ = ["ZoneRenderResult", "batch_reads", "render_plain_zones", "render_zone"]
