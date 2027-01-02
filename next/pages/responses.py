"""The `Cache-Control`, custom headers, framing and `X-Robots-Tag` of a page response.

`cache` and `frame_ancestors` apply to their own page, `headers` to every page below.
"""

from __future__ import annotations

import functools
import logging
import re
import reprlib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Final, TypedDict

from django.core.exceptions import ImproperlyConfigured
from django.template.response import SimpleTemplateResponse
from django.utils.cache import patch_cache_control, patch_vary_headers

from next.caches import SETTINGS, PageCache
from next.conf.compression import OPT_OUT
from next.conf.settings import fail_loudly
from next.conf.shapes import is_int
from next.csrf import (
    CsrfDelivery,
    csrf_delivery,
    defer_token,
    nonce_minted,
    token_minted,
)
from next.deps.cache import render_dep_cache
from next.deps.resolver import current_resolver
from next.diagnostics import FailureLog, degraded, degraded_status
from next.pages.compression import page_compress
from next.pages.frames import allow_framing, frame_sources
from next.pages.loaders import AncestorStamps
from next.pages.metadata.markers import NOINDEX_DIRECTIVES, Metadata, robots_directives
from next.pages.metadata.resolve import published_metadata, robots_contents
from next.permissions.access import declarations
from next.requests import COOKIE, held_next, next_of, vary_of
from next.site.headers import ROBOTS_HEADER, reads_robots, stamp_site_robots
from next.utils import middleware_installed, vary_on


if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from django.http import HttpRequest
    from django.http.response import HttpResponseBase

    from .manager import Page


logger = logging.getLogger(__name__)

_failures = FailureLog(logger)


class CacheDict(TypedDict, total=False):
    """The `cache` of a page as `Cache-Control` directives, ages in seconds."""

    public: bool
    max_age: int
    s_maxage: int
    stale_while_revalidate: int
    stale_if_error: int
    immutable: bool
    no_store: bool
    no_cache: bool
    must_revalidate: bool
    vary: list[str]


type HeadersDict = Mapping[str, str | None]
"""The `headers` of a page, where `None` removes a header an ancestor page set."""

CACHE_FLAGS: Final = ("public", "immutable", "no_store", "no_cache", "must_revalidate")
CACHE_AGES: Final = ("max_age", "s_maxage", "stale_while_revalidate", "stale_if_error")
CACHE_KEYS: Final = frozenset((*CACHE_FLAGS, *CACHE_AGES, "vary"))
"""The keys a `CacheDict` may carry."""

CDN_HEADERS: Final = (
    "CDN-Cache-Control",
    "Cloudflare-CDN-Cache-Control",
    "Surrogate-Control",
)
"""The headers a CDN reads in place of `Cache-Control`, removed when made private."""

_CDN_NAMES: Final = frozenset(name.lower() for name in CDN_HEADERS)

CACHE_HEADERS: Final = frozenset(
    {"age", "cache-control", "expires", "vary", *(name.lower() for name in CDN_HEADERS)}
)
"""The lower-cased caching header names only `cache` sets, the CDN-targeted ones too.

A value set through `headers` would remain on a response the framework makes private.
"""

CSP_HEADERS: Final = frozenset(
    {"content-security-policy", "content-security-policy-report-only"}
)
"""The lower-cased policy headers the CSP middleware sets.

Django's CSP middleware and django-csp skip a response that already carries one, so a
page value would replace the site policy and its nonce.
"""

FRAME_HEADERS: Final = frozenset({"x-frame-options"})
"""The lower-cased framing header `frame_ancestors` lifts, so a page never sets it."""

FORBIDDEN_HEADERS: Final = (
    CACHE_HEADERS
    | CSP_HEADERS
    | FRAME_HEADERS
    | {
        "connection",
        "content-length",
        "content-type",
        "set-cookie",
        "transfer-encoding",
        "x-robots-tag",
    }
)
"""The lower-cased header names a page may not set, because the framework sets them."""

_GRANTS: Final = frozenset(
    {
        "public",
        "max-age",
        "s-maxage",
        "stale-while-revalidate",
        "stale-if-error",
        "immutable",
    }
)
"""The `Cache-Control` directives that let a cache keep a copy or serve it stale."""
_SHARED: Final = frozenset({"public", "s_maxage"})
_ASKING: Final = frozenset({"no_store", "no_cache"})
_BROWSER_AGES: Final = ("max_age", "stale_while_revalidate", "stale_if_error")
"""The ages for which the browser of one visitor may show a copy it keeps."""
_REUSING: Final = frozenset({*_BROWSER_AGES, "immutable"})
_PERSONAL: Final = _SHARED | {"private"}
_SHARING: Final = frozenset({"public", "s-maxage"})
"""The `Cache-Control` directives that let a shared cache store a response."""
_WITHHOLDING: Final = frozenset({"private", "no-store"})
_REPLACED: Final = _SHARING | {"private"}
_TOKEN: Final = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
_UNSENDABLE: Final = re.compile(r"[^\t\x20-\x7e]")
"""Match a control character or a non-ASCII character, which no header value allows."""
_BLOCKING: Final = NOINDEX_DIRECTIVES | {"nofollow"}
_SUCCESS: Final = range(200, 300)
_NOT_MODIFIED: Final = 304
_UNRESOLVED: Final = "unresolved"
_CACHEABLE: Final = frozenset({"GET", "HEAD"})

_CACHE_SHAPE: Final = (
    "seconds as an int, False, a CacheDict or a callable returning one"
)
_ANSWER_SHAPE: Final = "seconds as an int, False, a CacheDict or None"
"""The shapes a callable `cache` may return, `None` declaring no cache."""


@dataclass(frozen=True, slots=True)
class CacheControl:
    """The `Cache-Control` directives and `Vary` names one `cache` declaration sets."""

    directives: tuple[tuple[str, int | bool], ...]
    vary: tuple[str, ...] = ()
    text: str = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Write the header value once, as most responses carry no other to merge."""
        parts = (
            name if value is True else f"{name}={value}"
            for name, value in self.directives
        )
        object.__setattr__(self, "text", ", ".join(parts).replace("_", "-"))

    @property
    def shared(self) -> bool:
        """Whether the directives ask a shared cache such as a CDN to keep a copy."""
        return any(name in _SHARED for name, _value in self.directives)

    @property
    def stores(self) -> bool:
        """Whether any cache may store the response."""
        return all(name != "no_store" for name, _value in self.directives)

    @property
    def seconds(self) -> int | None:
        """Return the freshness lifetime, `s_maxage` when `max_age` is unset."""
        ages = dict(self.directives)
        age = ages.get("max_age", ages.get("s_maxage"))
        return age if is_int(age) else None

    @property
    def reused(self) -> bool:
        """Whether a browser may show its copy again without asking for the page."""
        held = dict(self.directives)
        return _ASKING.isdisjoint(held) and any(held.get(age) for age in _BROWSER_AGES)

    def ageless(self) -> CacheControl:
        """Return the directives without what lets a browser show its copy again."""
        kept = tuple(pair for pair in self.directives if pair[0] not in _REUSING)
        return CacheControl(kept, self.vary)

    def private(self) -> CacheControl:
        """Return the directives with every shared-cache permission dropped."""
        kept = tuple(pair for pair in self.directives if pair[0] not in _PERSONAL)
        return CacheControl((("private", True), *kept), self.vary)

    def apply(self, response: HttpResponseBase) -> None:
        """Add the directives and the `Vary` names to what `response` carries.

        Django writes an empty `Cache-Control` for no directive, so Vary-only skips it.
        """
        if self.text:
            if response.has_header("Cache-Control"):
                patch_cache_control(response, **dict(self.directives))
            else:
                response.headers["Cache-Control"] = self.text
        if self.vary:
            patch_vary_headers(response, self.vary)


PRIVATE: Final = CacheControl((("private", True),))
"""The directive of a page only its visitor may keep, where it declares no other."""

NO_STORE: Final = CacheControl((("private", True), ("no_store", True)))
"""The directives `cache = False` sets, which forbid every cache to store a copy."""

SHARED_CACHE_GUARD: Final = "next.middleware.SharedCacheGuardMiddleware"
"""The middleware that settles the shared cache of every response, or a subclass."""


@dataclass(frozen=True, slots=True)
class SharedOffer:
    """The shared cache a page declared, which only its final response is granted.

    Until then the response carries `stamp`, the private form, and no CDN header.
    """

    control: CacheControl
    file_path: Path
    stamp: str
    cdn: tuple[tuple[str, str], ...] = ()

    def stands(self, response: HttpResponseBase) -> bool:
        """Whether `response` still is the page answer, or the 304 that copies it."""
        return is_page(response) and response.get("Cache-Control") == self.stamp

    def grant(self, response: HttpResponseBase) -> None:
        """Replace the stamp on `response` with the shared cache and its CDN headers."""
        response.headers["Cache-Control"] = self.control.text
        for name, value in self.cdn:
            response.headers[name] = value


def _from_mapping(value: Mapping[object, object]) -> CacheControl | None:
    """Read a `CacheDict`, where `no_store` removes `public` and `s_maxage`."""
    directives: list[tuple[str, int | bool]] = [
        (name, True) for name in CACHE_FLAGS if value.get(name) is True
    ]
    for name in CACHE_AGES:
        age = value.get(name)
        if is_int(age) and age >= 0:
            directives.append((name, age))
    if value.get("no_store") is True:
        directives = [pair for pair in directives if pair[0] not in _SHARED]
    vary = value.get("vary")
    names = (
        tuple(name for name in vary if is_header_name(name))
        if isinstance(vary, list | tuple)
        else ()
    )
    if not directives and not names:
        return None
    return CacheControl(tuple(directives), names)


def cache_control(value: object) -> CacheControl | None:
    """Normalise a static `cache` value, returning `None` for a wrong shape.

    An int of seconds is the age alone, the `CacheDict` naming only `max_age`.
    """
    if value is False:
        return NO_STORE
    if is_int(value):
        return CacheControl((("max_age", value),)) if value >= 0 else None
    if isinstance(value, Mapping):
        return _from_mapping(value)
    return None


def _mapping_problems(value: Mapping[object, object]) -> list[str]:
    """Return the problems of a `CacheDict`, one per unknown key or misshapen value."""
    unknown = sorted(str(key) for key in value if key not in CACHE_KEYS)
    problems = [f"unknown keys {', '.join(unknown)}"] if unknown else []
    problems.extend(
        f"{name} must be a bool"
        for name in CACHE_FLAGS
        if value.get(name) is not None and not isinstance(value.get(name), bool)
    )
    for name in CACHE_AGES:
        age = value.get(name)
        if age is not None and not (is_int(age) and age >= 0):
            problems.append(f"{name} must be seconds as an int of 0 or more")
    vary = value.get("vary")
    if vary is not None and not (
        isinstance(vary, list | tuple) and all(is_header_name(name) for name in vary)
    ):
        problems.append("vary must be a list of header names")
    if value.get("public") is True and value.get("no_store") is True:
        problems.append("public contradicts no_store")
    return problems


def cache_problems(value: object, *, callable_allowed: bool = True) -> list[str]:
    """Return the problems that keep a `cache` declaration from applying as written."""
    if value is None or value is False or (callable_allowed and callable(value)):
        return []
    if is_int(value):
        return [] if value >= 0 else ["the age is negative"]
    if isinstance(value, Mapping):
        return _mapping_problems(value)
    return [f"expected {_CACHE_SHAPE}"]


def is_header_name(value: object) -> bool:
    """Whether `value` is a valid HTTP header name."""
    return isinstance(value, str) and _TOKEN.fullmatch(value) is not None


def is_header_value(value: object) -> bool:
    """Whether `value` is single-line ASCII text without a control character."""
    return isinstance(value, str) and _UNSENDABLE.search(value) is None


def _usable_header(name: object, value: object) -> bool:
    """Whether a page may send the header `name` with `value`, `None` removing it."""
    return (
        is_header_name(name)
        and str(name).lower() not in FORBIDDEN_HEADERS
        and (value is None or is_header_value(value))
    )


def headers_problems(value: object) -> list[str]:
    """Return the problems that keep a `headers` declaration from being sent."""
    if value is None:
        return []
    if not isinstance(value, Mapping):
        return ["expected a mapping of header names to text or None"]
    problems: list[str] = []
    for name, header in value.items():
        if not is_header_name(name):
            problems.append(f"{name!r} is not a valid header name")
        elif name.lower() in CACHE_HEADERS:
            problems.append(f"{name} is set by cache, so declare the caching there")
        elif name.lower() in CSP_HEADERS:
            problems.append(
                f"{name} would replace the site policy, so declare it through the "
                "CSP middleware, or the framing through frame_ancestors"
            )
        elif name.lower() in FRAME_HEADERS:
            problems.append(f"{name} is lifted by frame_ancestors, so declare it there")
        elif name.lower() in FORBIDDEN_HEADERS:
            problems.append(f"{name} is set by the framework")
        if header is not None and not is_header_value(header):
            problems.append(
                f"the value of {name!r} must be ASCII text on one line, with no "
                "control character"
            )
    return problems


@dataclass(frozen=True, slots=True)
class ResponsePolicy:
    """The cache, headers, framing and robots header of one page response.

    `robots` is the static `X-Robots-Tag` used when no head was rendered, a false
    `compress` keeps the page out of compression, and a `personal` page is never shared.
    """

    cache: CacheControl | None = None
    headers: tuple[tuple[str, str], ...] = ()
    robots: str | None = None
    compress: bool = True
    frame: tuple[str, ...] | None = None
    personal: bool = False
    stamp: CacheControl = field(init=False, repr=False, compare=False)
    offered: CacheControl | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Make the cache private unless an open page asks a shared cache to keep it.

        HTTP lets any cache store a response that does not forbid it, an age alone too.
        `stamp` is the private form, `offered` the shared one the last seam may grant.
        """
        cache = self.cache
        stamp = PRIVATE if cache is None else cache.private()
        offered = None
        if cache is not None and cache.shared and not self.personal:
            offered = cache
        object.__setattr__(self, "cache", offered or stamp)
        object.__setattr__(self, "stamp", stamp)
        object.__setattr__(self, "offered", offered)

    @property
    def shared(self) -> bool:
        """Whether a shared cache may store the response, deferring the CSRF token."""
        return self.offered is not None

    @property
    def refusal(self) -> CacheControl:
        """Return the cache of a response that is no success, which keeps no age."""
        return PRIVATE if self.stamp.stores else NO_STORE


@dataclass(frozen=True, slots=True)
class _Declared:
    """The declarations of the `page.py` files above one page, with their load stamps.

    `dynamic` holds a callable `cache`, `policy` the rest, `uncached` drops its cache.
    `epoch` holds the registry and declaration counters the personal flag was read at.
    """

    ancestors: AncestorStamps
    epoch: tuple[int, int]
    policy: ResponsePolicy
    uncached: ResponsePolicy
    zone: ResponsePolicy
    dynamic: Callable[..., object] | None
    refused: bool = False


_DECLARED: PageCache[Path, _Declared] = PageCache(depends=(SETTINGS,))


def _merge_headers(merged: dict[str, tuple[str, str | None]], value: object) -> None:
    """Merge one `headers` mapping over the ancestor ones, matching names by case."""
    if not isinstance(value, Mapping):
        return
    for name, header in value.items():
        if _usable_header(name, header):
            merged[name.lower()] = (name, header)


def _epoch(page: Page) -> tuple[int, int]:
    """Return the counters a registration or an access declaration moves."""
    return page.epoch, declarations.version


def _read_declared(page: Page, file_path: Path) -> _Declared:
    """Read `cache` from the page and `headers` from each `page.py`, the root first.

    A page its access or a guard step gates is personal, read before the chain loads.
    """
    epoch = _epoch(page)
    ancestors, modules = AncestorStamps.begin(file_path).loaded()
    merged: dict[str, tuple[str, str | None]] = {}
    own: object = None
    frame: tuple[str, ...] | None = None
    for path, module in zip(ancestors.paths, modules, strict=True):
        if module is None:
            continue
        _merge_headers(merged, getattr(module, "headers", None))
        if path == file_path:
            own = getattr(module, "cache", None)
            frame = frame_sources(getattr(module, "frame_ancestors", None))
    headers = tuple(
        (name, header) for name, header in merged.values() if header is not None
    )
    static = page.static_metadata(file_path)
    compress = page_compress(file_path) is not False
    uncached = ResponsePolicy(
        None,
        headers,
        _static_robots(static.metadata),
        compress=compress,
        frame=frame,
        personal=page.personal(file_path),
    )
    return _Declared(
        ancestors=ancestors,
        epoch=epoch,
        policy=replace(uncached, cache=cache_control(own)),
        uncached=uncached,
        zone=ResponsePolicy(headers=headers, compress=compress, frame=frame),
        dynamic=own if callable(own) else None,
        refused=static.refused,
    )


def _revalidated(page: Page, held: _Declared) -> _Declared | None:
    """Return `held` while no `page.py` it was read from has reloaded, else `None`."""
    if held.epoch != _epoch(page):
        return None
    ancestors = held.ancestors.revalidated()
    if ancestors is None:
        return None
    return held if ancestors is held.ancestors else replace(held, ancestors=ancestors)


def _declared(page: Page, file_path: Path) -> _Declared:
    """Return the declarations above `file_path`, read again once one reloads."""
    stored = _DECLARED.get(file_path)
    held = None if stored is None else _revalidated(page, stored)
    if held is None:
        held = _read_declared(page, file_path)
    elif held.refused:
        # A memo hit skips the chain read, so the refusal is reported for this render.
        page.static_metadata(file_path)
    if held is not stored:
        _DECLARED[file_path] = held
    return held


def zone_policy(page: Page, file_path: Path) -> ResponsePolicy:
    """Return the policy of a zone response, the page headers alone.

    A zone response is never stored and carries no head, so it needs no cache or robots.
    """
    return _declared(page, file_path).zone


def response_policy(
    page: Page,
    file_path: Path,
    request: HttpRequest,
    *,
    url_kwargs: Mapping[str, object],
    dep_cache: dict[str, object] | None = None,
    response: HttpResponseBase | None = None,
) -> ResponsePolicy:
    """Return the policy of a full page, reading the static part once per reload.

    Only `GET` or `HEAD` receives a cache, and a callable `cache` is run only then.
    """
    held = _declared(page, file_path)
    if request.method not in _CACHEABLE:
        return held.uncached
    func = held.dynamic
    if func is None:
        return held.policy
    if response is not None and not _carries_cache(response):
        return held.uncached
    cache = render_dep_cache(request) if dep_cache is None else dep_cache
    return replace(
        held.policy, cache=_dynamic_cache(func, file_path, request, cache, url_kwargs)
    )


def _dynamic_cache(
    func: Callable[..., object],
    file_path: Path,
    request: HttpRequest,
    dep_cache: dict[str, object],
    url_kwargs: Mapping[str, object],
) -> CacheControl | None:
    """Evaluate a callable `cache`, falling back to `NO_STORE` when it fails.

    A response with an unknown policy must not be stored, so a failure disables caching.
    """
    guard = _failures.guard(
        ("cache", file_path),
        "The callable cache in %s raised, so the page is sent with Cache-Control: "
        "private, no-store. Make it return %s.",
        file_path,
        _ANSWER_SHAPE,
    )
    with guard:
        resolved = current_resolver().resolve_dependencies(
            func, request=request, _cache=dep_cache, _stack=[], **url_kwargs
        )
        value = func(**resolved)
    if guard.failed:
        return NO_STORE
    problems = cache_problems(value, callable_allowed=False)
    if not problems:
        return cache_control(value)
    message = (
        f"The callable cache in {file_path} returned {reprlib.repr(value)}, and "
        f"{', '.join(problems)}, so the page is sent with Cache-Control: private, "
        f"no-store. Make it return {_ANSWER_SHAPE}."
    )
    if fail_loudly():
        raise ImproperlyConfigured(message)
    _failures.warn(("cache", file_path), message)
    return NO_STORE


def prepare_page_render(policy: ResponsePolicy, request: HttpRequest) -> None:
    """Prepare the render of a full page according to its policy.

    CSRF is deferred as `CSRF_DELIVERY` asks, and a page some cache keeps is flagged.
    """
    mode = csrf_delivery()
    if mode is CsrfDelivery.LAZY or (mode is CsrfDelivery.AUTO and policy.shared):
        defer_token(request)
    if policy.shared:
        mark_shared_render(request)
    if policy.stamp.reused:
        next_of(request).reused_render = True


def reused_render(request: HttpRequest | None) -> bool:
    """Whether the browser may show the page of this render again from its cache."""
    held = held_next(request)
    return held is not None and held.reused_render


def mark_fresh_render(request: HttpRequest) -> None:
    """Mark a render of what the next press changes, so a browser asks for it again."""
    next_of(request).fresh_render = True


def _stamp_of(policy: ResponsePolicy, request: HttpRequest) -> CacheControl:
    """Return the private cache of the page, no age left on a fresh render."""
    held = held_next(request)
    if held is not None and held.fresh_render:
        return policy.stamp.ageless()
    return policy.stamp


def mark_shared_render(request: HttpRequest) -> None:
    """Mark a render a shared cache may store, so its HTML must not show a visitor."""
    next_of(request).shared_render = True


def shared_render(request: HttpRequest | None) -> bool:
    """Whether a shared cache may store the response this render builds."""
    held = held_next(request)
    return held is not None and held.shared_render


def mark_personal_render(request: HttpRequest | None) -> None:
    """Mark a render whose HTML is specific to one visitor, so it stays private."""
    if request is not None:
        next_of(request).personal_render = True


def personal_render(request: HttpRequest | None) -> bool:
    """Whether this render put visitor-specific content into its HTML."""
    held = held_next(request)
    return held is not None and held.personal_render


def cookie_varies(request: HttpRequest | None) -> bool:
    """Whether the HTML of this response depends on a cookie."""
    return COOKIE in vary_of(request)


def stamp_vary[R: HttpResponseBase](response: R, request: HttpRequest) -> R:
    """Name in `Vary` the headers `request` is marked with, a lazy response's later."""
    if isinstance(response, SimpleTemplateResponse) and not response.is_rendered:
        response.add_post_render_callback(
            functools.partial(stamp_vary, request=request)
        )
        return response
    marked = vary_of(request)
    if marked:
        vary_on(response, marked)
    return response


def _warn_private(file_path: Path) -> None:
    """Log per page, at the `FailureLog` rate, that its shared cache is made private."""
    _failures.warn(
        ("private", file_path),
        "%s declares a shared cache, but its response follows the visitor through a "
        "cookie, the session, the CSRF token, the consent, a CSP nonce or the "
        "Authorization header, so it is sent with Cache-Control: private.",
        file_path,
    )


def drop_cdn_headers(response: HttpResponseBase) -> None:
    """Remove every header in `CDN_HEADERS` from `response`."""
    for name in CDN_HEADERS:
        response.headers.pop(name, None)


def _take_cdn_headers(response: HttpResponseBase) -> tuple[tuple[str, str], ...]:
    """Remove the headers in `CDN_HEADERS` from `response` and return them."""
    headers = response.headers
    taken = tuple((name, headers[name]) for name in CDN_HEADERS if name in headers)
    drop_cdn_headers(response)
    return taken


def _offer(request: HttpRequest, offer: SharedOffer) -> None:
    """Leave `offer` on `request`, warning when no middleware is there to grant it.

    Nothing shares the page until `settle_shared_cache` grants it on the last seam.
    """
    next_of(request).shared_offer = offer
    if not middleware_installed(SHARED_CACHE_GUARD):
        _failures.warn(
            ("guard", offer.file_path),
            "%s declares a shared cache, but settings.MIDDLEWARE does not list %s, "
            "which alone grants it, so the page is sent with Cache-Control: private. "
            "List the middleware first.",
            offer.file_path,
            SHARED_CACHE_GUARD,
        )


def _sets_cookie(response: HttpResponseBase) -> bool:
    """Whether `response` sets a cookie, through its jar or a raw header."""
    return bool(response.cookies) or response.has_header("Set-Cookie")


def follows_visitor(request: HttpRequest) -> bool:
    """Whether the render of `request` read the visitor by now, so it stays private.

    An `Authorization` header or a read CSP nonce makes it personal too.
    """
    if (
        token_minted(request)
        or request.META.get("HTTP_AUTHORIZATION")
        or personal_render(request)
        or cookie_varies(request)
        or nonce_minted(request)
    ):
        return True
    session = getattr(request, "session", None)
    return bool(getattr(session, "accessed", False))


def _personal(request: HttpRequest, response: HttpResponseBase) -> bool:
    """Whether `response` is specific to the visitor, by a cookie, session or HTML."""
    return _sets_cookie(response) or follows_visitor(request)


def _directive(part: str) -> str:
    """Return the lower-cased name of one `Cache-Control` directive."""
    return part.split("=", 1)[0].strip().lower()


def _storable(response: HttpResponseBase, names: set[str]) -> bool:
    """Whether a shared cache may store `response` under its current headers."""
    if not _SHARING.isdisjoint(names):
        return True
    if any(name in response for name in CDN_HEADERS):
        return True
    if not _WITHHOLDING.isdisjoint(names):
        return False
    return "max-age" in names or "Expires" in response


def _take_back(request: HttpRequest, response: HttpResponseBase) -> None:
    """Make private a response a shared cache would store with the cookie it sets."""
    directives = [
        part.strip()
        for part in response.get("Cache-Control", "").split(",")
        if part.strip()
    ]
    if not _storable(response, {_directive(part) for part in directives}):
        return
    kept = [part for part in directives if _directive(part) not in _REPLACED]
    response["Cache-Control"] = ", ".join(("private", *kept))
    drop_cdn_headers(response)
    patch_vary_headers(response, (COOKIE,))
    match = request.resolver_match
    _failures.warn(
        _UNRESOLVED if match is None else match.view_name,
        "The response to %s set a cookie under a shared Cache-Control, so it is sent "
        "private. Find the view or middleware that sets the cookie, or drop the "
        "shared cache of that response.",
        request.path,
    )


def settle_shared_cache(request: HttpRequest, response: HttpResponseBase) -> None:
    """Decide once, on the final response, whether a shared cache may store it.

    The offer of a page holds only while the response still carries its stamp.
    """
    held = held_next(request)
    offer = None if held is None else held.shared_offer
    if offer is None or not offer.stands(response):
        if _sets_cookie(response):
            _take_back(request, response)
    elif _personal(request, response):
        _warn_private(offer.file_path)
    else:
        offer.grant(response)


def unshare(request: HttpRequest) -> None:
    """Take back the offer of a shared cache, for a response nothing may share.

    A response whose `Cache-Control` no longer is the stamp needs no call.
    """
    next_of(request).shared_offer = None


def _after_render(
    policy: ResponsePolicy,
    request: HttpRequest,
    response: HttpResponseBase,
    *,
    stamped: bool,
) -> None:
    """Set the status and the robots headers of a lazily rendered response.

    A `stamped` one keeps no age if its render failed or showed what a press changes.
    """
    if stamped and response.get("Cache-Control") == policy.stamp.text:
        control = _stamp_of(policy, request) if is_page(response) else policy.refusal
        response.headers["Cache-Control"] = control.text
    _finish(response, policy, request)


def is_page(response: HttpResponseBase) -> bool:
    """Whether `response` is the page, a success or the 304 that confirms a stored one.

    A cache updates the stored copy from the headers of a 304, so every header of the
    page, `Vary` included, goes by this answer.
    """
    status = response.status_code
    return status in _SUCCESS or status == _NOT_MODIFIED


def _carries_cache(response: HttpResponseBase) -> bool:
    """Whether a page cache applies to `response`, the page with no `Cache-Control`."""
    return is_page(response) and not response.has_header("Cache-Control")


def _apply_cache(
    response: HttpResponseBase,
    policy: ResponsePolicy,
    request: HttpRequest,
    file_path: Path,
    names: set[str],
) -> None:
    """Set the private cache on a response whose header `names` hold no `Cache-Control`.

    Only the page takes the ages it declares, any other status is private alone. The
    headers a CDN reads first go, and come back when the shared offer is granted.
    """
    page = is_page(response)
    control = _stamp_of(policy, request) if page else policy.refusal
    cdn = () if _CDN_NAMES.isdisjoint(names) else _take_cdn_headers(response)
    response.headers["Cache-Control"] = control.text
    if control.vary:
        patch_vary_headers(response, control.vary)
    if page and policy.offered is not None:
        _offer(request, SharedOffer(policy.offered, file_path, control.text, cdn))


def never_store(response: HttpResponseBase) -> None:
    """Send `response` as `private, no-store`, with no CDN cache header.

    A directive that grants no copy stays, such as the `no-transform` of a stream.
    """
    held = response.get("Cache-Control")
    if held:
        kept = (part.strip() for part in held.split(","))
        response["Cache-Control"] = ", ".join(
            part for part in kept if part and _directive(part) not in _GRANTS
        )
    drop_cdn_headers(response)
    NO_STORE.apply(response)


def _blocks(content: str | None) -> bool:
    """Whether the robots `content` holds a directive that blocks indexing or links."""
    return content is not None and not _BLOCKING.isdisjoint(robots_directives(content))


def robots_tag(robots: str | None, googlebot: str | None) -> str | None:
    """Return the `X-Robots-Tag` value of a page, `None` unless a directive blocks.

    It names one agent, so the directives for every agent beat the googlebot ones.
    """
    if _blocks(robots):
        return robots
    if _blocks(googlebot):
        return f"googlebot: {googlebot}"
    return None


def _static_robots(meta: Metadata) -> str | None:
    """Return the `X-Robots-Tag` value the static metadata of a page requires."""
    return robots_tag(*robots_contents(meta, indexable=True))


def _stamp_headers(
    response: HttpResponseBase, policy: ResponsePolicy, request: HttpRequest
) -> None:
    """Add the `headers` and the framing of the page, keeping what the response set.

    A page that opts out of compression marks the response for every compressor.
    """
    for name, value in policy.headers:
        response.headers.setdefault(name, value)
    if policy.frame is not None:
        allow_framing(response, request, policy.frame)
    if not policy.compress:
        setattr(response, OPT_OUT, False)


def frame_page_response(
    page: Page, file_path: Path, request: HttpRequest, response: HttpResponseBase
) -> None:
    """Let the sites the page at `file_path` names frame a response rendering it."""
    frame = _declared(page, file_path).zone.frame
    if frame is not None:
        allow_framing(response, request, frame)


def _finish(
    response: HttpResponseBase, policy: ResponsePolicy, request: HttpRequest
) -> None:
    """Set the status and the robots headers of a page response.

    A degraded page is made private last, as the robots header may contain a failure.
    """
    status = degraded_status()
    if status is not None:
        response.status_code = status
    stamp_site_robots(response, request)
    resolved = published_metadata(held_next(request))
    tag = (
        policy.robots
        if resolved is None
        else robots_tag(resolved.robots, resolved.googlebot)
    )
    if tag is not None and reads_robots(response):
        response.headers.setdefault(ROBOTS_HEADER, tag)
    if degraded():
        never_store(response)


def finish_response[R: HttpResponseBase](
    response: R, policy: ResponsePolicy, request: HttpRequest, file_path: Path
) -> R:
    """Set the headers, the cache and the robots header of a page on its response.

    A response `render()` built keeps its headers, and one unrendered gets these later.
    """
    _stamp_headers(response, policy, request)
    names = {name.lower() for name in response.headers}
    stamped = "cache-control" not in names and not degraded()
    if stamped:
        _apply_cache(response, policy, request, file_path, names)
    if isinstance(response, SimpleTemplateResponse) and not response.is_rendered:
        response.add_post_render_callback(
            functools.partial(_after_render, policy, request, stamped=stamped)
        )
    else:
        _finish(response, policy, request)
    return response


def finish_zone_response[R: HttpResponseBase](
    response: R, policy: ResponsePolicy, request: HttpRequest
) -> R:
    """Set the headers and the site robots header of a page on a zone response.

    Many CDNs ignore `Vary`, so a bare zone response is sent `private, no-store`.
    """
    _stamp_headers(response, policy, request)
    if not response.has_header("Cache-Control"):
        NO_STORE.apply(response)
    stamp_site_robots(response, request)
    if degraded():
        never_store(response)
    return response


__all__ = [
    "CACHE_AGES",
    "CACHE_FLAGS",
    "CACHE_HEADERS",
    "CACHE_KEYS",
    "CDN_HEADERS",
    "CSP_HEADERS",
    "FORBIDDEN_HEADERS",
    "FRAME_HEADERS",
    "NO_STORE",
    "SHARED_CACHE_GUARD",
    "CacheControl",
    "CacheDict",
    "HeadersDict",
    "ResponsePolicy",
    "SharedOffer",
    "cache_control",
    "cache_problems",
    "cookie_varies",
    "drop_cdn_headers",
    "finish_response",
    "finish_zone_response",
    "follows_visitor",
    "frame_page_response",
    "headers_problems",
    "is_header_name",
    "is_header_value",
    "is_page",
    "mark_fresh_render",
    "mark_personal_render",
    "mark_shared_render",
    "never_store",
    "personal_render",
    "prepare_page_render",
    "response_policy",
    "reused_render",
    "robots_tag",
    "settle_shared_cache",
    "shared_render",
    "stamp_vary",
    "unshare",
    "zone_policy",
]
