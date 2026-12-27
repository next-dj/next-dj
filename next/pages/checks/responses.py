"""System checks for what a page response carries and how it delivers the CSRF token."""

from __future__ import annotations

import reprlib
from typing import TYPE_CHECKING, Final, cast

from django.conf import settings
from django.core.checks import CheckMessage, Tags
from django.template.defaulttags import CsrfTokenNode
from django.template.library import SimpleNode
from django.urls import NoReverseMatch
from django.utils import translation

from next.checks import NEXT, register
from next.checks.common import RunMemo
from next.checks.urlconfs import active_urlconf, in_urlconf, urlconf_name
from next.conf import next_framework_settings
from next.conf.settings import user_settings
from next.csrf import CsrfDelivery, csrf_delivery, csrf_url, delivery_mode
from next.discovery import first_visit, get_route_manager, iter_scanned_page_pairs
from next.pages.codes import (
    E_PAGE_CSRF_DELIVERY_UNKNOWN,
    E_PAGE_CSRF_ENDPOINT_UNROUTED,
    E_PAGE_PERSONAL_SHARED_CACHE,
    E_PAGE_RESPONSE_DECLARATION_INVALID,
    E_PAGE_SHARED_CACHE_GUARD_MISPLACED,
    E_PAGE_SHARED_CACHE_GUARD_MISSING,
    W_PAGE_CSRF_SESSIONS_PRIVATE,
    W_PAGE_SHARED_CSRF_TOKEN_TAG,
    W_PAGE_SHARED_LOCALE_MIXED,
)
from next.pages.frames import frame_problems
from next.pages.loaders import load_python_module_memo
from next.pages.manager import page
from next.pages.responses import (
    SHARED_CACHE_GUARD,
    cache_control,
    cache_problems,
    headers_problems,
)
from next.urlconfs import served_urlconfs
from next.utils import is_middleware, middleware_listed

from .addresses import page_urlconfs, urlconfs_of
from .composed import iter_composed_pages


if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from django.template.base import Template

    from next.checks import CheckCode
    from next.urlconfs import Urlconf


_LOCALE_MIDDLEWARE: Final = "django.middleware.locale.LocaleMiddleware"
_RUNTIME_TAG: Final = "collect_scripts"
_MIN_LANGUAGES: Final = 2
_NAMED_PAGES: Final = 3
_UPDATE_CACHE: Final = "django.middleware.cache.UpdateCacheMiddleware"
_GUARD_HINT: Final = (
    f"List {SHARED_CACHE_GUARD} first in settings.MIDDLEWARE, or directly below "
    "UpdateCacheMiddleware where that is listed."
)


def _page_modules() -> Iterator[tuple[Path, object, object, object]]:
    """Yield each routed `page.py` that imports, with its response declarations."""
    route_manager, _errors = get_route_manager()
    if route_manager is None:
        return
    seen: set[Path] = set()
    for router in route_manager.backends:
        for _url_path, page_path in iter_scanned_page_pairs(router):
            if not first_visit(page_path, seen):
                continue
            module = load_python_module_memo(page_path)
            if module is not None:
                yield (
                    page_path,
                    getattr(module, "cache", None),
                    getattr(module, "headers", None),
                    getattr(module, "frame_ancestors", None),
                )


@register(NEXT)
def check_page_response_declarations(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Require readable response declarations in every `page.py` (`next.pages.E053`)."""
    errors: list[CheckMessage] = []
    for page_path, cache, headers, frame in _page_modules():
        for name, value, problems in (
            ("cache", cache, cache_problems(cache)),
            ("headers", headers, headers_problems(headers)),
            ("frame_ancestors", frame, frame_problems(frame)),
        ):
            if problems:
                errors.append(
                    E_PAGE_RESPONSE_DECLARATION_INVALID.emit(
                        f"{page_path} declares {name} = {reprlib.repr(value)}, and "
                        f"{', '.join(problems)}. The response does not carry it as "
                        "written.",
                        obj=str(page_path),
                    )
                )
    return errors


@register(NEXT)
def check_csrf_delivery(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Require `CSRF_DELIVERY` to name a delivery mode (`next.pages.E054`)."""
    raw = user_settings()
    value = None if raw is None else raw.get("CSRF_DELIVERY")
    if not isinstance(value, str) or delivery_mode(value):
        return []
    modes = ", ".join(repr(mode.value) for mode in CsrfDelivery)
    return [
        E_PAGE_CSRF_DELIVERY_UNKNOWN.emit(
            f"NEXT_FRAMEWORK['CSRF_DELIVERY'] is {value!r}, which names no delivery "
            f"mode, so the first page render raises. Write one of {modes}.",
            obj=settings,
        )
    ]


@register(NEXT)
def check_csrf_endpoint_reversible(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Require the token endpoint where a page may defer its token (`next.pages.E039`).

    `auto` defers only on a page a shared cache may store, so it needs one such page.
    """
    if not delivery_mode(next_framework_settings.CSRF_DELIVERY):
        return []
    mode = csrf_delivery()
    if mode is CsrfDelivery.EAGER:
        return []
    if mode is CsrfDelivery.LAZY:
        return _unrouted_endpoints(mode, page_urlconfs())
    shared = shared_page_paths()
    return _unrouted_endpoints(mode, urlconfs_of(shared)) if shared else []


def _unrouted_endpoints(
    mode: CsrfDelivery, urlconfs: tuple[Urlconf, ...]
) -> list[CheckMessage]:
    """Return an error for each of `urlconfs` the token endpoint has no address in."""
    errors: list[CheckMessage] = []
    for urlconf in urlconfs:
        try:
            with active_urlconf(urlconf):
                csrf_url()
        except NoReverseMatch:
            where = urlconf_name(urlconf)
            errors.append(
                E_PAGE_CSRF_ENDPOINT_UNROUTED.emit(
                    f"NEXT_FRAMEWORK['CSRF_DELIVERY'] is {mode.value!r}, so a page may "
                    f"leave its CSRF token to the _next/csrf/ endpoint, but {where} "
                    "does not route it. Pages fall back to embedding the token.",
                    hint=f"Add path('', include('next.urls')) to {where}.",
                    obj=settings,
                )
            )
    return errors


def _declared_shared(cache: object) -> bool:
    """Whether a `cache` may let a shared cache store the page.

    A callable returns its value per request, so the check counts it as shared.
    """
    if callable(cache):
        return True
    control = cache_control(cache)
    return control is not None and control.shared


def _named(page_path: Path) -> str:
    """Return the name of a page, marked when its `cache` is a callable."""
    module = load_python_module_memo(page_path)
    if callable(getattr(module, "cache", None)):
        return f"{page_path} (callable cache)"
    return str(page_path)


def _listed(pages: tuple[Path, ...]) -> str:
    """Return the names of the first few pages and the count of the rest."""
    named = ", ".join(_named(path) for path in pages[:_NAMED_PAGES])
    rest = len(pages) - _NAMED_PAGES
    return f"{named} and {rest} more" if rest > 0 else named


_declaring_paths: RunMemo[tuple[Path, ...]] = RunMemo()
_shared_paths: RunMemo[tuple[Path, ...]] = RunMemo()


def _declaring_shared() -> tuple[Path, ...]:
    """Return each routed page declaring a cache a shared cache may hold, once a run."""
    route_manager, _errors = get_route_manager()
    if route_manager is None:
        return ()
    return _declaring_paths.get(
        route_manager,
        lambda: tuple(
            path
            for path, cache, _headers, _frame in _page_modules()
            if _declared_shared(cache)
        ),
    )


def shared_page_paths() -> tuple[Path, ...]:
    """Return each routed page a shared cache may store, a personal one never."""
    route_manager, _errors = get_route_manager()
    if route_manager is None:
        return ()
    return _shared_paths.get(
        route_manager,
        lambda: tuple(path for path in _declaring_shared() if not page.personal(path)),
    )


def private_pages_warning(cause: str, code: CheckCode) -> list[CheckMessage]:
    """Warn that a setting makes every page a CDN may store private, for `cause`."""
    pages = shared_page_paths()
    if not pages:
        return []
    return [
        code.emit(
            "Every page declaring a cache a CDN may hold is sent with Cache-Control: "
            f"private, since {cause} Pages affected: {_listed(pages)}.",
            obj=settings,
        )
    ]


def _guard_position(middleware: list[str]) -> int | None:
    """Return where the shared cache guard or a subclass sits, `None` when unlisted."""
    for index, entry in enumerate(middleware):
        if is_middleware(entry, SHARED_CACHE_GUARD):
            return index
    return None


def _misplaced(middleware: list[str], position: int) -> list[str]:
    """Return what keeps the guard at `position` from settling the final response."""
    above = [
        entry
        for entry in middleware[:position]
        if not is_middleware(entry, _UPDATE_CACHE)
    ]
    below = [
        entry
        for entry in middleware[position + 1 :]
        if is_middleware(entry, _UPDATE_CACHE)
    ]
    problems = []
    if above:
        problems.append(
            f"{', '.join(above)} above it, where a cookie reaches a response the "
            "guard already let a shared cache store"
        )
    if below:
        problems.append(
            f"{', '.join(below)} below it, where no page is shared yet, so it "
            "stores none"
        )
    return problems


@register(NEXT)
def check_shared_cache_guard(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Require the guard on the last seam of the response where a page is shared.

    Only `UpdateCacheMiddleware` may sit above it, to store what the guard settled.
    """
    pages = shared_page_paths()
    if not pages:
        return []
    declared = (
        f"{len(pages)} routed pages declare a cache a CDN may hold, {pages[0]} "
        "among them"
    )
    middleware = list(settings.MIDDLEWARE)
    position = _guard_position(middleware)
    if position is None:
        return [
            E_PAGE_SHARED_CACHE_GUARD_MISSING.emit(
                f"{declared}, but settings.MIDDLEWARE does not list "
                f"{SHARED_CACHE_GUARD}. A page only offers its shared cache and "
                "that middleware alone grants it, on the final response, so every "
                "such page is sent with Cache-Control: private.",
                hint=_GUARD_HINT,
                obj=settings,
            )
        ]
    problems = _misplaced(middleware, position)
    if not problems:
        return []
    return [
        E_PAGE_SHARED_CACHE_GUARD_MISPLACED.emit(
            f"{declared}, and settings.MIDDLEWARE lists {' and '.join(problems)}. "
            f"The guard is {SHARED_CACHE_GUARD}.",
            hint=_GUARD_HINT,
            obj=settings,
        )
    ]


@register(NEXT)
def check_personal_shared_cache(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Refuse a shared cache on a page its access gates (`next.pages.E059`)."""
    return [
        E_PAGE_PERSONAL_SHARED_CACHE.emit(
            f"{_named(page_path)} declares a cache a CDN may hold, but its access "
            "rule or a guard step answers each visitor by who they are, so it is sent "
            "with Cache-Control: private. Drop public and s_maxage, as an age alone "
            "is sent private.",
            obj=str(page_path),
        )
        for page_path in _declaring_shared()
        if page.personal(page_path)
    ]


@register(NEXT)
def check_csrf_in_session(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn when `CSRF_USE_SESSIONS` makes shared pages private (`next.pages.W019`)."""
    if not getattr(settings, "CSRF_USE_SESSIONS", False):
        return []
    return private_pages_warning(
        "CSRF_USE_SESSIONS reads the session on every request. Keep the CSRF token "
        "in its cookie, or drop the shared cache.",
        W_PAGE_CSRF_SESSIONS_PRIVATE,
    )


def shared_pages() -> Iterator[tuple[Path, Template]]:
    """Yield each page whose `cache` may let a shared cache store it, never personal."""
    for page_path, template in iter_composed_pages():
        module = load_python_module_memo(page_path)
        if _declared_shared(getattr(module, "cache", None)) and not page.personal(
            page_path
        ):
            yield page_path, template


def renders_runtime(template: Template) -> bool:
    """Whether the template renders the runtime, which posts with the CSRF token."""
    nodes = cast("list[SimpleNode]", template.nodelist.get_nodes_by_type(SimpleNode))
    return any(getattr(node.func, "__name__", None) == _RUNTIME_TAG for node in nodes)


def shared_warning(page_path: Path, text: str, code: CheckCode) -> CheckMessage:
    """Return a warning about a page a CDN may store, `text` naming the problem."""
    return code.emit(
        f"{_named(page_path)} declares a cache a CDN may hold, but {text}",
        obj=str(page_path),
    )


def _csrf_token_tag(page_path: Path, template: Template) -> CheckMessage | None:
    """Return `next.pages.W017` for a shared page rendering `{% csrf_token %}`."""
    if not template.nodelist.get_nodes_by_type(CsrfTokenNode):
        return None
    return shared_warning(
        page_path,
        "it renders {% csrf_token %}, which sets the CSRF cookie, so every response "
        "is sent with Cache-Control: private. Post through {% form %}, which leaves "
        "the token to the runtime.",
        W_PAGE_SHARED_CSRF_TOKEN_TAG,
    )


def _pages_language_prefixed() -> bool | None:
    """Whether the page routes carry a language prefix, `None` when it is unknown.

    The token endpoint shares the include of the pages, so its address is checked.
    """
    codes = [code for code, _name in settings.LANGUAGES][:_MIN_LANGUAGES]
    addresses: set[str] = set()
    for code in codes:
        with translation.override(code):
            try:
                addresses.add(csrf_url())
            except NoReverseMatch:
                return None
    return len(addresses) > 1


def _mixed_urlconfs() -> frozenset[Urlconf]:
    """Return the URLconfs where one URL serves languages a shared cache would mix."""
    if not middleware_listed(settings.MIDDLEWARE, _LOCALE_MIDDLEWARE):
        return frozenset()
    if len(settings.LANGUAGES) < _MIN_LANGUAGES:
        return frozenset()
    mixed: set[Urlconf] = set()
    for urlconf in served_urlconfs():
        with active_urlconf(urlconf):
            if _pages_language_prefixed() is False:
                mixed.add(urlconf)
    return frozenset(mixed)


@register(Tags.templates, NEXT)
def check_shared_page_responses(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about a shared page that sets the CSRF cookie or mixes languages."""
    warnings: list[CheckMessage] = []
    mixed = _mixed_urlconfs()
    for page_path, template in shared_pages():
        warning = _csrf_token_tag(page_path, template)
        if warning is not None:
            warnings.append(warning)
        warnings.extend(
            shared_warning(
                page_path,
                "LocaleMiddleware picks its language per request outside "
                f"i18n_patterns(){in_urlconf(urlconf)}, so a CDN hands one language "
                "to every visitor. Route the pages through i18n_patterns().",
                W_PAGE_SHARED_LOCALE_MIXED,
            )
            for urlconf in urlconfs_of([page_path])
            if urlconf in mixed
        )
    return warnings


__all__ = [
    "check_csrf_delivery",
    "check_csrf_endpoint_reversible",
    "check_csrf_in_session",
    "check_page_response_declarations",
    "check_personal_shared_cache",
    "check_shared_cache_guard",
    "check_shared_page_responses",
    "renders_runtime",
    "shared_page_paths",
    "shared_pages",
    "shared_warning",
]
