"""The request-bound patch envelope builder and its PatchResponse."""

import logging
import reprlib
import time
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    TypedDict,
    Unpack,
    cast,
    overload,
    override,
)
from urllib.parse import urljoin, urlsplit, urlunsplit

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.utils.functional import Promise

from next.assets.assets import default_kinds
from next.assets.collector import default_placeholders
from next.assets.manager import get_asset_manager
from next.assets.runtime import RESERVED_PAYLOAD_KEYS, html_finish
from next.conf.durations import duration_ms, parse_duration
from next.conf.router import router_enabled
from next.deps import render_dep_cache
from next.diagnostics import FailureLog, type_name
from next.errors import DurationError
from next.forms.origin import (
    OriginMatch,
    form_origin,
    resolve_url_to_match,
    return_path,
    visit_of,
)
from next.forms.uid import current_origin_path, posted_origin_path
from next.pages import page as page_manager
from next.pages.access import PageRefusal
from next.pages.grants import admitted_visit
from next.pages.metadata import resolve_metadata
from next.pages.metadata.fold import fold_metadata
from next.pages.metadata.normalize import normalize_metadata
from next.pages.metadata.scope import contain_site_refusal, site_segment
from next.pages.visits import Visit, render_visit
from next.ports import marked_zones
from next.seeding import JS_CONTEXT_KEY, JS_SERIALIZERS_KEY
from next.serializers import BUILTIN
from next.utils import redirect_or_fallback, text_of

from . import keys
from .envelope import Asset, Envelope, FormMeta, Patch
from .errors import (
    BuiltinPatchOpError,
    CrossSiteHrefError,
    DynamicForeignPageError,
    ForeignPageNotAuthorizedError,
    LayerHrefWithoutZoneError,
    OriginUnavailableError,
    RelativeHrefError,
    ReservedContextKeyError,
    ReservedEventNameError,
    UnknownContextNameError,
    UnknownDedupeError,
    UnknownPatchOpError,
    UnknownZoneError,
    UnsafeHrefError,
)
from .headers import (
    CONTENT_TYPE,
    VARY_HEADERS,
    VERSION,
    is_partial_request,
    partial_intent,
    vary_on,
)
from .hrefs import same_site, web
from .intercept import pick_intercept
from .manager import asset_version, partial_backend_manager
from .registry import BUILTIN_OPS, patch_op_registry, standalone_zones, zones_served
from .render import render_zone
from .values import as_detail, as_target, as_text, as_value, unescaped


if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager
    from urllib.parse import SplitResult

    from next.assets.collector import AssetCollector
    from next.pages.metadata import Metadata, MetadataDict, ResolvedMetadata, Text
    from next.pages.metadata.dicts import Url
    from next.pages.metadata.markers import Segment
    from next.serializers import JsonSerializer

    from .render import ZoneRenderResult


_failures = FailureLog(logging.getLogger(__name__))

_SEE_OTHER = 303
_SHORTEST_WINDOW = "1ms"
_SAFE_METHODS = frozenset({"GET", "HEAD"})
_NO_STORE = "private, no-store"
_META_SOURCE = "Patches.meta"
_STYLESHEET = "link"
_TOAST_LEVELS: dict[str, int] = {
    "info": messages.INFO,
    "success": messages.SUCCESS,
    "warning": messages.WARNING,
    "error": messages.ERROR,
}

# Framework-owned bus events, refused to event() so an app cannot forge one.
_RESERVED_EVENT_NAMES: frozenset[str] = frozenset({"ready", "context-updated"})
_RESERVED_EVENT_PREFIXES: tuple[str, ...] = ("partial:", "next:")

DedupeMode = Literal["key", "id"]
_DEDUPE_MODES: frozenset[str] = frozenset({"key", "id"})

HistoryMode = Literal["push", "replace"]
_HISTORY_MODES: frozenset[str] = frozenset({"push", "replace"})

_FOREIGN_ZONE_ROUTE: frozenset[str] = frozenset({"zone", "page", "url_kwargs"})
_ZONE_ROUTE: frozenset[str] = frozenset({"zone", "overrides", "context"})
_FORM_ROUTE: frozenset[str] = frozenset({"form"})
_TARGET_ROUTE: frozenset[str] = frozenset()

# The navigation fields a value of the project may reach, the rest being literals.
_PROJECT_FIELDS: frozenset[str] = frozenset({keys.SCRIPTS, keys.CONSENT})

_EVENT_DETAIL = "Patches.event(detail=...)"
_ZONE_CONTEXT = "Patches.morph(context={{'{}': ...}})"

type ZoneContext = Mapping[str, Any] | bool


class MorphRoute(TypedDict, total=False):
    """The keyword selectors of `Patches.morph` and the options each route takes."""

    zone: "Text"
    overrides: "Mapping[str, Any] | None"
    page: "Path | Url"
    url_kwargs: "Mapping[str, Any] | None"
    form: "Text"
    context: ZoneContext


_MORPH_KEYS: frozenset[str] = MorphRoute.__optional_keys__


def _given(name: str, value: object) -> bool:
    """Whether a morph keyword was passed with a value other than its no-op."""
    return value is not True if name == "context" else bool(value)


def _head_fields(
    folded: "Metadata", canonical: "Url | Literal[True] | None"
) -> "Metadata":
    """Return the fold with `canonical` and without the blocks a meta operation omits.

    The cleared blocks are never resolved, so their URLs and JSON-LD cost nothing.
    """
    return replace(
        folded,
        canonical=canonical,
        alternates=None,
        og=None,
        twitter=None,
        icons=(),
        manifest=None,
        links=(),
        jsonld=(),
        breadcrumbs=(),
    )


def _head_extras(resolved: "ResolvedMetadata") -> dict[str, object]:
    """Return the wire keys of a meta operation in envelope order."""
    extras = {
        "title": unescaped(resolved.title),
        "description": unescaped(resolved.description),
        "canonical": resolved.canonical,
        "robots": resolved.robots,
    }
    return {
        key: None if text is None else as_text(f"{_META_SOURCE}({key}=...)", text)
        for key, text in extras.items()
    }


def _admit(
    page_path: Path,
    request: HttpRequest,
    url_kwargs: dict[str, object],
    visit: Visit | None = None,
) -> None:
    """Raise `ForeignPageNotAuthorizedError` unless a page admits a visit of a URL.

    Without `visit` the request is the visit, its cache shared with the render. A
    handler may have written before, so a `visit` reads no row the request loaded.
    """
    cache = render_dep_cache(request) if visit is None else {}
    outcome = page_manager.admits(page_path, request, url_kwargs, cache, visit=visit)
    if isinstance(outcome, PageRefusal):
        error = outcome.error
        if error is not None and not isinstance(error, PermissionDenied):
            raise error
        raise ForeignPageNotAuthorizedError(page_path, outcome.status)


def finished_zone(html: str) -> str:
    """Return zone `html` through the active-link pass the response binds, if any."""
    marks = html_finish.get()
    return html if marks is None else marks(html)


def _local_url(base: str, href: str) -> str:
    """Return `href` resolved against `base` as a path with its query and fragment.

    A leading run of slashes and backslashes folds into one, never read as a host.
    """
    parts = urlsplit(urljoin(base, href))
    path = "/" + parts.path.lstrip("/\\")
    return urlunsplit(("", "", path, parts.query, parts.fragment))


def _page_address(url: str) -> str:
    """Return the path and query a visit of a resolved URL requests, no fragment."""
    return _local_url("/", url).partition("#")[0]


def _anchored(parts: "SplitResult") -> bool:
    """Whether a split href names its path alone, as a URL or a rooted path."""
    return bool(parts.scheme or parts.netloc) or parts.path.startswith(("/", "\\"))


def _request_base(request: HttpRequest) -> str:
    """Return the URL of `request` as a base, a leading `//` folded to one slash."""
    return "/" + current_origin_path(request).lstrip("/")


def _own_visit(request: HttpRequest) -> Visit:
    """Return the visit of the URL of `request`, a query only a GET keeps."""
    url = _request_base(request) if request.method in {"GET", "HEAD"} else None
    return Visit(url, request.resolver_match)


def _added_kwargs(
    match: OriginMatch | None, added: Mapping[str, object]
) -> dict[str, object]:
    """Return the kwargs of a URL with `added`, refusing a value the URL contradicts.

    A guard reads the URL, so another value would render a page it never answered for.
    """
    given = {} if match is None else match.url_kwargs
    clash = sorted(
        name for name in added if name in given and added[name] != given[name]
    )
    if clash:
        msg = (
            f"Patches.morph(url_kwargs=...) contradicts the URL in page= on {clash}. "
            "Pass the URL that names the page meant, without these kwargs."
        )
        raise ValueError(msg)
    return {**given, **added}


def _window_ms(within: object) -> int:
    """Return the window of a refresh in whole milliseconds, from a `"1s"` text."""
    text = text_of(within)
    with suppress(DurationError):
        if parse_duration(text) >= parse_duration(_SHORTEST_WINDOW):
            return duration_ms(text)
    msg = (
        "Patches.refresh(within=...) takes text with a unit, like '1s' or '500ms', "
        f"from {_SHORTEST_WINDOW} up to one day, got {reprlib.repr(within)}."
    )
    raise DurationError(msg)


def _is_reserved_event(name: str) -> bool:
    """Return True when the name belongs to the framework client-bus channel."""
    return name in _RESERVED_EVENT_NAMES or name.startswith(_RESERVED_EVENT_PREFIXES)


class Patches:
    """Request-bound builder of a patch envelope.

    A method takes the value of its call as plain data, so its text holds the language
    of that moment and a later change of the value never reaches the client.
    """

    def __init__(
        self,
        request: HttpRequest | None,
        *,
        version: "Text | None" = None,
        echo_of: "Text | None" = None,
    ) -> None:
        """Start an empty builder bound to the request, or to no request at all.

        `version` pins the asset version, `echo_of` lets an SSE subscriber skip it.
        """
        self._request = request
        self._version = (
            asset_version()
            if version is None
            else as_text("Patches(version=...)", version)
        )
        self._ops: list[Patch] = []
        self._assets: list[Asset] = []
        self._form: FormMeta | None = None
        self._csrf: Mapping[str, Any] | None = None
        self._request_id = (
            None if echo_of is None else as_text("Patches(echo_of=...)", echo_of)
        )
        self._origin: OriginMatch | None = None
        self._origin_resolved = False
        self._origin_authorized = False
        self._spread: Mapping[str, JsonSerializer | None] | None = None
        self._zone_context_index: int | None = None
        self._navigation: dict[str, Any] | None = None
        self._rendered: int | None = None

    @classmethod
    def versioned(
        cls,
        version: "Text",
        *,
        echo_of: "Text | None" = None,
        request: HttpRequest | None = None,
    ) -> "Patches":
        """Start an empty builder stamped with a literal version.

        For paths that already hold the version, `request` scopes asset URLs.
        """
        return cls(request, version=version, echo_of=echo_of)

    @property
    def version(self) -> str:
        """Return the asset version stamped on the envelope."""
        return self._version

    @property
    def request(self) -> HttpRequest | None:
        """Return the request the builder is bound to, or None for a detached one."""
        return self._request

    def reading(self) -> "Patches":
        """Note that the reply of an action begins to read what it shows, once.

        The runtime orders two replies that crossed by it, so a render notes it first.
        """
        request = self._request
        if (
            self._rendered is None
            and request is not None
            and request.method not in _SAFE_METHODS
        ):
            self._rendered = time.time_ns() // 1_000_000
        return self

    @overload
    def morph(self, target: "Mapping[str, Any]", html: "Text" = "") -> "Patches": ...

    @overload
    def morph(
        self,
        *,
        zone: "Text",
        overrides: "Mapping[str, Any] | None" = None,
        context: ZoneContext = True,
    ) -> "Patches": ...

    @overload
    def morph(
        self,
        *,
        zone: "Text",
        page: "Path | Url",
        url_kwargs: "Mapping[str, Any] | None" = None,
    ) -> "Patches": ...

    @overload
    def morph(self, *, form: "Text", html: "Text") -> "Patches": ...

    def morph(
        self,
        target: "Mapping[str, Any] | None" = None,
        html: "Text | None" = None,
        **route: Unpack[MorphRoute],
    ) -> "Patches":
        """Morph a target into HTML, the default verb.

        A keyword belonging to another route raises rather than being dropped.
        """
        zone = route.get("zone")
        page = route.get("page")
        form = route.get("form")
        if zone is not None and page is not None:
            self._refuse(_FOREIGN_ZONE_ROUTE, route, target=target, html=html)
            return self.morph_foreign_zone(
                zone, page, url_kwargs=route.get("url_kwargs")
            )
        if zone is not None:
            self._refuse(_ZONE_ROUTE, route, target=target, html=html)
            return self.morph_zone(
                zone,
                overrides=route.get("overrides"),
                context=route.get("context", True),
            )
        if form is not None:
            self._refuse(_FORM_ROUTE, route, target=target)
            return self.morph_form(form, "" if html is None else html)
        self._refuse(_TARGET_ROUTE, route)
        if not target:
            msg = "morph() needs a target mapping, or a zone or form selector."
            raise TypeError(msg)
        return self._append_morph(
            as_target("Patches.morph(target=...)", target),
            "" if html is None else as_text("Patches.morph(html=...)", html),
            extract=False,
        )

    @staticmethod
    def _refuse(owned: frozenset[str], route: MorphRoute, **positional: object) -> None:
        """Raise when a morph route is passed a keyword another route owns.

        A falsy value names nothing, and neither does the default `context=True`.
        """
        if route.keys() <= owned and not any(positional.values()):
            return
        unexpected = sorted(route.keys() - _MORPH_KEYS)
        if unexpected:
            msg = f"morph() got an unexpected keyword argument {unexpected[0]!r}"
            raise TypeError(msg)
        named = sorted(
            name
            for name, value in (*route.items(), *positional.items())
            if name not in owned and _given(name, value)
        )
        if named:
            msg = f"morph() got {named}, which the selected route does not accept."
            raise TypeError(msg)

    def _append_morph(
        self, target: dict[str, Any], html: str, *, extract: bool
    ) -> "Patches":
        """Record one morph op of plain data with an optional extract flag."""
        extras = {"extract": True} if extract else {}
        return self._write(Patch(op="morph", target=target, html=html, extras=extras))

    def _write(self, patch: Patch) -> "Patches":
        """Record an op that changes the page, read by now at the latest."""
        self._ops.append(patch)
        return self.reading()

    def morph_result(self, result: "ZoneRenderResult") -> "Patches":
        """Morph every zone of a render in place, a paging link beside its own list."""
        for name, html in result.html.items():
            target = {keys.ZONE: name}
            if name in result.links:
                target[keys.LIST] = result.links[name]
            self._append_morph(target, finished_zone(html), extract=False)
        return self

    def morph_zone(
        self,
        zone: "Text",
        *,
        overrides: "Mapping[str, Any] | None" = None,
        context: ZoneContext = True,
    ) -> "Patches":
        """Render the named zone of the page serving it and morph it in place.

        Its client context follows as a zone GET's does, a mapping merged over it.
        """
        zone = as_text("Patches.morph(zone=...)", zone)
        self.reading()
        self._authorize_origin()
        served = self._served_page(zone)
        if served is not None:
            request = self._require_request()
            origin = visit_of(self._origin_match())
            _admit(served, request, self._origin_url_kwargs(), origin)
        with self._origin_visit() as visit:
            result = render_zone(
                self._resolve_page_path() if served is None else served,
                (zone,),
                visit,
                url_kwargs=self._origin_url_kwargs(),
                overrides=dict(overrides) if overrides else None,
            )
        self._collect_zone_assets(result)
        self.morph_result(result)
        if context is False:
            return self
        data = self._zone_context(result)
        if context is not True:
            data.update(self._wire_context(_ZONE_CONTEXT, context))
        if data:
            self._add_context(data)
            self._zone_context_index = len(self._ops) - 1
        return self

    def morph_foreign_zone(
        self,
        zone: "Text",
        page: "Path | Url",
        *,
        url_kwargs: "Mapping[str, Any] | None" = None,
    ) -> "Patches":
        """Render a zone of a foreign page out of band, once that page admits a visit.

        A URL gives the visit its query and kwargs, which `url_kwargs` may only add to.
        A page named by path is visited at the posted origin, else where the request is.
        """
        zone = as_text("Patches.morph(zone=...)", zone)
        if not isinstance(page, Path):
            page = as_text("Patches.morph(page=...)", page)
        self.reading()
        request = self._require_request()
        foreign_path, match = self._foreign_page(page)
        kwargs = _added_kwargs(match, url_kwargs or {})
        named = match or self._origin_match()
        visited = _own_visit(request) if named is None else named.visit
        _admit(foreign_path, request, kwargs, visited)
        if page_manager.renders(foreign_path):
            raise DynamicForeignPageError(foreign_path)
        with admitted_visit(request, visited) as visit:
            result = render_zone(foreign_path, (zone,), visit, url_kwargs=kwargs)
        self._collect_zone_assets(result)
        return self.morph_result(result)

    def _foreign_page(self, page: "Path | str") -> "tuple[Path, OriginMatch | None]":
        """Return the file of a foreign page and the match of the URL that names it."""
        if isinstance(page, Path):
            return page, None
        match = resolve_url_to_match(_page_address(page), self._require_request())
        page_path = None if match is None else match.page_path
        if page_path is None:
            msg = f'No page resolves the URL "{page}" for an out-of-band morph.'
            raise LookupError(msg)
        return page_path, match

    def morph_url(
        self, href: "Url", *zones: "Text", history: HistoryMode = "push"
    ) -> "Patches":
        """Morph zones of the page at a same-site URL, rendered for a GET visit of it.

        The address bar moves to `href` in the same envelope, so the page and URL agree.
        """
        href = as_text("Patches.morph_url(href=...)", href)
        names = tuple(as_text("Patches.morph_url(*zones)", zone) for zone in zones)
        if not names:
            msg = "morph_url() needs at least one zone."
            raise TypeError(msg)
        action = as_text("Patches.morph_url(history=...)", history)
        if action not in _HISTORY_MODES:
            msg = f"morph_url() got history={action!r}, expected 'push' or 'replace'."
            raise ValueError(msg)
        self.reading()
        request = self._require_request()
        target = self._local_href(href)
        address = _page_address(target)
        match = resolve_url_to_match(address, request)
        page_path = None if match is None else match.page_path
        if match is None or page_path is None:
            msg = f'No page resolves the URL "{href}" for a zone morph.'
            raise LookupError(msg)
        if page_manager.renders(page_path):
            raise DynamicForeignPageError(page_path)
        url_kwargs = dict(match.url_kwargs)
        with (
            render_visit(request, Visit(address, match.resolved)) as visit,
            marked_zones(request, address),
        ):
            _admit(page_path, visit, url_kwargs)
            served = standalone_zones(page_path)
            unknown = next((name for name in names if name not in served), None)
            if unknown is not None:
                raise UnknownZoneError(unknown, served)
            result = render_zone(page_path, names, visit, url_kwargs=url_kwargs)
            self._history(action, target).morph_result(result)
        return self.absorb_zone_result(result)

    def morph_form(self, uid: "Text", html: "Text") -> "Patches":
        """Extract-morph the form addressed by its uid into the given HTML."""
        return self._append_morph(
            {keys.FORM_SELECTOR: as_text("Patches.morph(form=...)", uid)},
            as_text("Patches.morph(html=...)", html),
            extract=True,
        )

    def replace(self, target: "Mapping[str, Any]", html: "Text") -> "Patches":
        """Replace the target node wholesale with the given HTML."""
        address = as_target("Patches.replace(target=...)", target)
        markup = as_text("Patches.replace(html=...)", html)
        return self._write(Patch(op="replace", target=address, html=markup))

    def inner(self, target: "Mapping[str, Any]", html: "Text") -> "Patches":
        """Replace only the contents of the target with the given HTML."""
        address = as_target("Patches.inner(target=...)", target)
        markup = as_text("Patches.inner(html=...)", html)
        return self._write(Patch(op="inner", target=address, html=markup))

    def append(
        self, target: "Mapping[str, Any]", html: "Text", *, dedupe: DedupeMode = "key"
    ) -> "Patches":
        """Append children to the target, deduplicating by key or id."""
        address = as_target("Patches.append(target=...)", target)
        return self._merge(
            "append", address, as_text("Patches.append(html=...)", html), dedupe
        )

    def prepend(
        self, target: "Mapping[str, Any]", html: "Text", *, dedupe: DedupeMode = "key"
    ) -> "Patches":
        """Prepend children to the target, deduplicating by key or id."""
        address = as_target("Patches.prepend(target=...)", target)
        return self._merge(
            "prepend", address, as_text("Patches.prepend(html=...)", html), dedupe
        )

    def _merge(
        self, op: str, target: dict[str, Any], html: str, dedupe: DedupeMode
    ) -> "Patches":
        """Record a merge op appending or prepending deduplicated children."""
        mode = as_text(f"Patches.{op}(dedupe=...)", dedupe)
        if mode not in _DEDUPE_MODES:
            raise UnknownDedupeError(mode)
        extras = {"dedupe": mode}
        return self._write(Patch(op=op, target=target, html=html, extras=extras))

    def remove(self, target: "Mapping[str, Any]") -> "Patches":
        """Remove the target node."""
        address = as_target("Patches.remove(target=...)", target)
        return self._write(Patch(op="remove", target=address))

    def refresh(self, *, zone: "Text", within: str | None = None) -> "Patches":
        """Ask the client to refetch the named zone with its own cookies.

        The refreshes of a zone inside one `within` window, as `"1s"`, share a GET.
        """
        extras: dict[str, Any] = {keys.ZONE: as_text("Patches.refresh(zone=...)", zone)}
        if within is not None:
            extras[keys.WITHIN] = _window_ms(within)
        self._ops.append(Patch(op="refresh", extras=extras))
        return self

    def context(self, **names: object) -> "Patches":
        """Merge named serialize provider values into the client context.

        Straight after a zone morph it merges into that morph's own context op.
        """
        data = self._wire_context("Patches.context({}=...)", names)
        index = self._zone_context_index
        if index is not None and index == len(self._ops) - 1:
            data = {**self._ops[index].extras["data"], **data}
            self._ops[index] = Patch(op="context", extras={"data": data})
            return self
        self._ops.append(Patch(op="context", extras={"data": data}))
        return self

    def _wire_context(self, where: str, names: "Mapping[str, Any]") -> dict[str, Any]:
        """Settle named provider values of the origin page for a context patch.

        A key goes through the serializer its page render writes it with.
        """
        reserved = RESERVED_PAYLOAD_KEYS & names.keys()
        if reserved:
            raise ReservedContextKeyError(frozenset(reserved))
        allowed = self._published_serializers()
        data: dict[str, Any] = {}
        for name, value in names.items():
            if name not in allowed:
                raise UnknownContextNameError(name, tuple(sorted(allowed)))
            key = as_text(where.format(name), name)
            data[key] = as_value(where, value, allowed[name], key)
        return data

    def _add_context(self, data: "Mapping[str, Any]") -> "Patches":
        """Record a context patch from already wire-ready provider values.

        The caller owns serialization, as the zone-GET path does through the collector.
        """
        self._ops.append(Patch(op="context", extras={"data": dict(data)}))
        return self

    def replace_context(self, data: "Mapping[str, Any]") -> "Patches":
        """Record a context patch that replaces the page-owned keys with wire values.

        A navigation sends the whole context of the new page, so stale keys drop.
        """
        self._ops.append(
            Patch(op="context", extras={"data": dict(data), keys.REPLACE: True})
        )
        return self

    def head(self, resolved: "ResolvedMetadata") -> "Patches":
        """Queue the meta op of a head already resolved by a page render."""
        self._ops.append(Patch(op="meta", extras=_head_extras(resolved)))
        return self

    def title(self, text: "Text") -> "Patches":
        """Queue a meta op that sets the document title alone."""
        title = unescaped(as_text("Patches.title(text=...)", text))
        self._ops.append(Patch(op="meta", extras={"title": title}))
        return self

    def navigation(self, fields: "Mapping[str, Any]") -> "Patches":
        """Attach the top-level fields of a navigation envelope, `keys.NAVIGATION_KEYS`.

        A key outside them raises, so a typo never reaches the wire unread.
        """
        unknown = sorted(set(fields) - set(keys.NAVIGATION_KEYS))
        if unknown:
            msg = f"navigation() got unknown fields {unknown}."
            raise TypeError(msg)
        self._navigation = {
            name: as_value("Patches.navigation({}=...)", value, BUILTIN, name)
            if name in _PROJECT_FIELDS and value is not None
            else value
            for name, value in fields.items()
        }
        return self

    def layer_open(
        self, *, zone: "Text | None" = None, href: "Url | None" = None
    ) -> "Patches":
        """Open a server-initiated layer, optionally seeding a zone or href.

        An href needs a zone and must stay on the site, or the call raises.
        """
        extras: dict[str, Any] = {}
        if zone is not None:
            extras[keys.ZONE] = as_text("Patches.layer_open(zone=...)", zone)
        if href is not None:
            href = as_text("Patches.layer_open(href=...)", href)
            if zone is None:
                raise LayerHrefWithoutZoneError(href)
            extras["href"] = self._local_href(href)
        self._ops.append(Patch(op="layer.open", extras=extras))
        return self

    def layer_close(
        self, *, result: object = None, dismiss: "Text | None" = None
    ) -> "Patches":
        """Close the layer the request came from with an accept result or a dismissal.

        A dismissal sets the boolean `dismiss` flag and carries the text under `reason`.
        """
        extras: dict[str, Any] = {}
        if result is not None:
            extras["result"] = as_value("Patches.layer_close(result=...)", result)
        if dismiss is not None:
            extras["dismiss"] = True
            extras["reason"] = as_text("Patches.layer_close(dismiss=...)", dismiss)
        self._ops.append(Patch(op="layer.close", extras=extras))
        return self

    def toast(self, text: "Text", variant: "Text" = "info") -> "Patches":
        """Show a toast, an event the runtime displays in a built-in container."""
        extras = {
            "text": as_text("Patches.toast(text=...)", text),
            "variant": as_text("Patches.toast(variant=...)", variant),
        }
        self._ops.append(Patch(op="toast", extras=extras))
        return self

    def event(self, name: "Text", detail: object = None) -> "Patches":
        """Dispatch a CustomEvent on document and the `Next.on` bus.

        A framework-owned name raises, so an app cannot forge a lifecycle event. The
        detail is a mapping, or a value the project serializer writes as an object.
        """
        name = as_text("Patches.event(name=...)", name)
        if _is_reserved_event(name):
            raise ReservedEventNameError(name)
        extras = {keys.EVENT_NAME: name, "detail": as_detail(_EVENT_DETAIL, detail)}
        self._ops.append(Patch(op="event", extras=extras))
        return self

    def push_url(self, href: "Url") -> "Patches":
        """Push the href, resolved against the page answered, onto the browser history.

        A cross-site href raises `CrossSiteHrefError`, never falling back to the origin.
        """
        url = as_text("Patches.push_url(href=...)", href)
        return self._history("push", self._local_href(url))

    def replace_url(self, href: "Url") -> "Patches":
        """Replace the current browser history entry with the href, resolved as well.

        The href must be same-site, as for `push_url`. No history entry is added.
        """
        url = as_text("Patches.replace_url(href=...)", href)
        return self._history("replace", self._local_href(url))

    def _history(self, action: str, url: str) -> "Patches":
        """Record the URL op that moves the address bar to an already local URL."""
        self._ops.append(Patch(op="url", extras={"action": action, "href": url}))
        return self

    def meta(self, metadata: "Text | MetadataDict") -> "Patches":
        """Queue a head update that folds `metadata` over the origin page as its own.

        A text value sets the title only. Without an origin it folds over `DEFAULTS`.
        """
        raw = {"title": metadata} if isinstance(metadata, str | Promise) else metadata
        segment = normalize_metadata(raw, source=_META_SOURCE)
        match = None if self._request is None else self._origin_match()
        page_path = None if match is None else match.page_path
        if match is None or page_path is None:
            contain_site_refusal()
            folded = fold_metadata((site_segment(), segment))
            # The action endpoint is not a page, so a self canonical names no address.
            canonical = None if folded.canonical is True else folded.canonical
            resolved = resolve_metadata(
                _head_fields(folded, canonical), request=self._request
            )
            extras = {
                key: value
                for key, value in _head_extras(resolved).items()
                if value is not None
            }
            self._ops.append(Patch(op="meta", extras=extras))
            return self
        address = self._head_address(match)
        here = match.resolved if address.partition("?")[0] == match.path else None
        with render_visit(self._require_request(), Visit(address, here)) as visit:
            origin_fold = self._fold_head(
                page_path,
                dict(match.url_kwargs),
                segment,
                visit,
                self._metadata_context,
                "in Patches.meta()",
            )
            if origin_fold is not None:
                self._append_head(origin_fold, visit)
        return self

    def _fold_head(
        self,
        page_path: "Path",
        url_kwargs: dict[str, object],
        segment: "Segment | None",
        visit: "HttpRequest",
        context_data: "Callable[[], dict[str, object]]",
        during: str,
    ) -> "Metadata | None":
        """Fold the chain of `page_path` under `segment`, None when a callable failed.

        Inherited callables read the view's `visit`, failures log as `FailureLog`.
        """
        with _failures.guard(
            page_path,
            f"The metadata that %s inherits raised %s {during}. The head is left "
            "unchanged and the rest of the patch applies. Fix the @page.metadata "
            "callable or the metadata it returns.",
            page_path,
            detail=type_name,
        ):
            return page_manager.fold_metadata(
                page_path,
                overlay=segment,
                request=visit,
                url_kwargs=url_kwargs,
                context_data=context_data,
            )
        return None

    def _append_head(self, folded: "Metadata", request: HttpRequest) -> None:
        """Queue the meta op resolving the fold against `request`."""
        resolved = resolve_metadata(
            _head_fields(folded, folded.canonical), request=request
        )
        self._ops.append(Patch(op="meta", extras=_head_extras(resolved)))

    def page_meta(
        self,
        page_path: "Path",
        url_kwargs: "Mapping[str, Any]",
        context: "Mapping[str, object]",
    ) -> None:
        """Queue the head of the intercept page serving a zone response.

        The callable reads the context the zone render built, so it runs none again.
        """
        request = self._require_request()
        folded = self._fold_head(
            page_path,
            dict(url_kwargs),
            None,
            request,
            lambda: dict(context),
            "on a zone response it serves",
        )
        if folded is not None:
            self._append_head(folded, request)

    def _head_address(self, match: "OriginMatch") -> str:
        """Return the address the head describes, the last queued URL if any."""
        queued = self._queued_href("url")
        return match.origin if queued is None else _page_address(queued)

    def redirect(self, href: "Url", *, external: bool = False) -> "Patches":
        """Drive a full client navigation to a server-authored href.

        An internal href resolves to a same-site local URL, an external one is http(s).
        """
        href = as_text("Patches.redirect(href=...)", href)
        if external:
            if not web(href):
                raise UnsafeHrefError(href)
            self._ops.append(Patch(op="visit", extras={"href": href, "external": True}))
        else:
            self._ops.append(Patch(op="visit", extras={"href": self._local_href(href)}))
        return self

    def op(self, name: "Text", /, **payload: object) -> "Patches":
        """Emit a custom verb registered through `register_patch_op`.

        A built-in verb is refused because its typed method owns the wire keys.
        """
        name = as_text("Patches.op(name)", name)
        if name in BUILTIN_OPS:
            raise BuiltinPatchOpError(name)
        if name not in patch_op_registry:
            raise UnknownPatchOpError(name)
        # A serializer may wrap what it writes, so only the values pass through it.
        extras = {
            as_text("Patches.op(**payload)", key): as_value(
                "Patches.op({}=...)", value, key=key
            )
            for key, value in payload.items()
        }
        return self._write(Patch(op=name, extras=extras))

    def add_asset(
        self, kind: "Text", url: "Url", *, inline: "Text | None" = None
    ) -> "Patches":
        """Record an authored asset reference in the envelope manifest.

        It passes the resolution a full render gives it, so both paths answer the same.
        """
        url = as_text("Patches.add_asset(url=...)", url)
        if inline is not None:
            inline = as_text("Patches.add_asset(inline=...)", inline)
        return self._record_asset(
            as_text("Patches.add_asset(kind=...)", kind),
            get_asset_manager().resolve_url(url) if url else url,
            inline=inline,
        )

    def _record_asset(
        self, kind: str, url: str, *, inline: str | None = None
    ) -> "Patches":
        """Record an already-resolved asset URL under the verb its kind registers.

        An inline body carries no URL, so it never reaches the per-render hook.
        """
        if not default_kinds.patchable(kind):
            return self
        load = default_kinds.load(kind, inline=inline is not None)
        self._assets.append(
            Asset(
                kind=kind,
                url=get_asset_manager().asset_url(url, request=self._request)
                if url
                else url,
                inline=inline,
                load=load,
                scope=keys.PAGE_SCOPE
                if load == _STYLESHEET and router_enabled()
                else None,
            )
        )
        return self

    def set_form(self, form: FormMeta) -> "Patches":
        """Attach the machine-readable form meta to the envelope."""
        self._form = form
        return self

    def set_csrf(self, csrf: "Mapping[str, Any]") -> "Patches":
        """Attach the rotated CSRF payload so the runtime refreshes tokens."""
        self._csrf = dict(csrf)
        return self

    def envelope(self) -> Envelope:
        """Return the assembled envelope value object."""
        return Envelope(
            version=self._version,
            ops=tuple(self._ops),
            assets=tuple(self._assets),
            form=self._form,
            csrf=self._csrf,
            request_id=self._request_id,
            navigation=self._navigation,
            rendered=self._rendered,
        )

    def response(self, fallback: "Url | None" = None) -> "PatchResponse | HttpResponse":
        """Assemble the response for the current request.

        Off the runtime it 303s to `fallback`, the visit or the origin, else to `/`,
        and queues every toast as a `django.contrib.messages` flash for the next page.
        """
        if fallback is not None:
            fallback = as_text("Patches.response(fallback=...)", fallback)
        request = self._request
        if request is not None and is_partial_request(request):
            backend = partial_backend_manager.get()
            body = backend.serialize_envelope(self.envelope())
            return PatchResponse(
                body, content_type=backend.content_type, version=self._version
            )
        if request is not None:
            self._flash_toasts(request)
        target = self._fallback_target(fallback)
        return redirect_or_fallback(target, "/", status=_SEE_OTHER)

    def _flash_toasts(self, request: HttpRequest) -> None:
        """Add each queued toast as a flash message when a middleware stores them."""
        for patch in self._ops:
            if patch.op == "toast":
                level = _TOAST_LEVELS.get(patch.extras["variant"], messages.INFO)
                messages.add_message(
                    request, level, patch.extras["text"], fail_silently=True
                )

    def _fallback_target(self, fallback: str | None) -> str:
        """Return the no-runtime target, `fallback` checked, the visit or return page.

        A request-free builder has no host, so `fallback` passes through unchecked.
        """
        if fallback is None:
            visit = self._queued_href("visit")
            return self._return_path() if visit is None else visit
        if self._request is None:
            return fallback
        return self._safe_url(fallback)

    def _return_path(self) -> str:
        """Return the return page a no-runtime fallback redirects to, else the URL."""
        request = self._request
        if request is None:
            return "/"
        return return_path(request) or request.path

    def _require_request(self) -> HttpRequest:
        """Return the bound request or raise when the builder has none."""
        if self._request is None:
            raise OriginUnavailableError
        return self._request

    def _queued_href(self, op: str) -> str | None:
        """Return the href of the last `op` operation queued so far, if any."""
        return next(
            (
                str(patch.extras["href"])
                for patch in reversed(self._ops)
                if patch.op == op
            ),
            None,
        )

    def _origin_match(self) -> "OriginMatch | None":
        """Resolve the request's posted origin once, memoised on the builder."""
        if not self._origin_resolved:
            self._origin = form_origin(self._require_request())
            self._origin_resolved = True
        return self._origin

    def _resolve_page_path(self) -> "Path":
        """Return the origin page path of the request, raising when it has none."""
        match = self._origin_match()
        page_path = None if match is None else match.page_path
        if page_path is None:
            raise OriginUnavailableError
        return page_path

    def _authorize_origin(self) -> None:
        """Ask the origin page for its admission of a visit, once per builder.

        Memoised, so several origin-zone morphs in one envelope run its guards once.
        """
        if self._origin_authorized:
            return
        page_path = self._resolve_page_path()
        request = self._require_request()
        visit = visit_of(self._origin_match())
        _admit(page_path, request, self._origin_url_kwargs(), visit)
        self._origin_authorized = True

    def _served_page(self, zone: str) -> "Path | None":
        """Return the intercept page serving `zone` of the request, else None.

        It picks over the whole zone set as the zone GET does, misses render the origin.
        """
        zones = partial_intent(self._require_request()).zones
        if not zones:
            return None
        rule = pick_intercept(self._resolve_page_path(), zones)
        if rule is None or zone not in zones_served(rule.file, rule.target_file):
            return None
        return rule.file

    def _metadata_context(self) -> dict[str, object]:
        """Return the origin render context for an inherited metadata callable.

        The callable reads the origin page context, so the origin guard runs first.
        """
        self._authorize_origin()
        return self._origin_render_context()

    def _origin_url_kwargs(self) -> dict[str, object]:
        """Return the URL kwargs of the origin page for a zone or component render."""
        match = self._origin_match()
        return dict(match.url_kwargs) if match is not None else {}

    def _origin_visit(self) -> "AbstractContextManager[HttpRequest]":
        """Return the block one render of the origin page runs in."""
        return admitted_visit(self._require_request(), visit_of(self._origin_match()))

    def _origin_render_context(self) -> dict[str, object]:
        """Return the render context of the origin page, built on a visit of its own."""
        with self._origin_visit() as visit:
            return page_manager.build_render_context(
                self._resolve_page_path(), visit, self._origin_url_kwargs()
            )

    def _published_serializers(self) -> "Mapping[str, JsonSerializer | None]":
        """Return the serialize=True names of the origin page with their serializers.

        A keyless provider spreads names only a run reveals, so it alone needs a build.
        """
        published = page_manager.contexts.published(self._resolve_page_path())
        if published is not None:
            return published
        spread = self._spread
        if spread is None:
            context = self._origin_render_context()
            names = cast("Mapping[str, object]", context.get(JS_CONTEXT_KEY, {}))
            chosen = cast(
                "Mapping[str, JsonSerializer]", context.get(JS_SERIALIZERS_KEY, {})
            )
            spread = self._spread = {name: chosen.get(name) for name in names}
        return spread

    def _collect_zone_assets(self, result: "ZoneRenderResult") -> "Patches":
        """Record the URL-form and inline-form assets a zone body collected.

        The collector already holds resolved URLs, so they are not resolved again.
        """
        for kind, body in result.inline_assets():
            self._record_asset(kind, "", inline=body)
        for kind, url in result.url_assets():
            self._record_asset(kind, url)
        return self

    def page_assets(self, collector: "AssetCollector") -> "Patches":
        """Record every asset a page render collected, its URLs already resolved.

        A navigation sends the whole page manifest, the client loading only the new.
        """
        for slot in default_placeholders:
            for asset in collector.assets_in_slot(slot.name):
                if asset.inline is not None:
                    self._record_asset(asset.kind, "", inline=asset.inline)
                elif asset.url:
                    self._record_asset(asset.kind, asset.url)
        return self

    def absorb_zone_result(self, result: "ZoneRenderResult") -> "Patches":
        """Record a zone render's assets and js-context delta.

        A reserved init-payload key is dropped, not raised, as the delta is no handler.
        """
        self._collect_zone_assets(result)
        delta = self._zone_context(result)
        if delta:
            self._add_context(delta)
        return self

    @staticmethod
    def _zone_context(result: "ZoneRenderResult") -> dict[str, Any]:
        """Return a zone render's js-context delta without the reserved payload keys."""
        return {
            name: value
            for name, value in result.js_context_delta().items()
            if name not in RESERVED_PAYLOAD_KEYS
        }

    def _is_same_site(self, href: str) -> bool:
        """Return True when `href` targets the bound request's host and scheme."""
        return same_site(href, self._require_request())

    def _safe_url(self, href: str) -> str:
        """Return `href` if it is same-site, else fall back to the return page."""
        if self._is_same_site(href):
            return href
        return self._return_path()

    def _require_same_site(self, href: str) -> str:
        """Return `href` if it is same-site, else raise for the caller bug.

        For in-app navigation sinks, where a cross-site href is a caller mistake.
        """
        if self._is_same_site(href):
            return href
        raise CrossSiteHrefError(href)

    def _local_href(self, href: str) -> str:
        """Return a same-site `href` as the local URL it names from the page answered.

        A URL of another scheme stays whole, so an https target never lands on http.
        """
        checked = self._require_same_site(href)
        parts = urlsplit(checked)
        if parts.scheme and parts.scheme != self._require_request().scheme:
            return checked
        if _anchored(parts):
            return _local_url("/", checked)
        base = self._href_base()
        if base is None:
            raise RelativeHrefError(href)
        return _local_url(base, checked)

    def _href_base(self) -> str | None:
        """Return the page a relative href resolves against, the posted origin or URL.

        The URL of an unsafe request is the action endpoint, so it names no page.
        """
        request = self._require_request()
        posted = posted_origin_path(request)
        if posted is not None:
            return posted
        if request.method in _SAFE_METHODS:
            return _request_base(request)
        return None


class _RefusedVisit(Patches):
    """A builder of the visit a denied action answers, a word no handler can write."""

    @override
    def redirect(self, href: "Url", *, external: bool = False) -> Patches:
        """Queue the visit marked `refused`, so the client ranks it below any action."""
        super().redirect(href, external=external)
        visit = self._ops.pop()
        self._ops.append(replace(visit, extras={**visit.extras, "refused": True}))
        return self


def redirected(
    request: HttpRequest, location: str, *, base: str = "", refused: bool = False
) -> Patches:
    """Return the visit a server-side redirect asks for, external off the site.

    A relative `Location` resolves against `base`, else the posted origin or the URL.
    """
    try:
        parts = urlsplit(location)
    except ValueError:
        raise UnsafeHrefError(location) from None
    if not _anchored(parts):
        page = base or posted_origin_path(request) or _request_base(request)
        location = _local_url(page, location)
    patches = _RefusedVisit(request) if refused else Patches(request)
    try:
        return patches.redirect(location)
    except CrossSiteHrefError:
        return patches.redirect(location, external=True)


class PatchResponse(HttpResponse):
    """HTTP response that carries a serialized patch envelope.

    Sent `Cache-Control: private, no-store` since many CDNs ignore `Vary`.
    """

    def __init__(
        self,
        body: bytes,
        *,
        content_type: str = CONTENT_TYPE,
        version: str | None = None,
        status: int = 200,
        vary: tuple[str, ...] = VARY_HEADERS,
    ) -> None:
        """Build the response from serialized envelope bytes, varied on `vary`."""
        super().__init__(content=body, content_type=content_type, status=status)
        if version is not None:
            self[VERSION] = version
        self["Cache-Control"] = _NO_STORE
        vary_on(self, vary)


__all__ = ["DedupeMode", "HistoryMode", "PatchResponse", "Patches"]
