"""System checks for the URL routing subsystem."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from django.conf import settings
from django.core.checks import CheckMessage, Tags
from django.urls import NoReverseMatch, Resolver404, resolve

from next.caches import FRAMEWORK
from next.checks import NEXT, SEO, register
from next.checks.common import WALK_HINT
from next.checks.urlconfs import active_urlconf, in_urlconf, urlconf_name
from next.conf import import_class_cached, next_framework_settings
from next.conf.checks import errors_for_unknown_keys
from next.conf.imports import instance_problem
from next.csrf import csrf_url, csrf_view
from next.discovery import get_page_roots, get_route_manager, page_tree_skip_names
from next.forms.uid import URL_NAME_FORM_ACTION, reverse_form_action
from next.grammar import is_route_group
from next.pages.access import routed_pages
from next.ports import form_routes_slot
from next.urlconfs import routed_views, served_urlconfs
from next.utils import TreeMount, missing_dirs_trees, resolve_base_dir

from .backends import (
    FILE_ROUTER_CONFIG_KEYS,
    FilePageBackend,
    PageBackend,
    RouteVisibility,
)
from .codes import (
    E_URLS_APP_DIRS_MISSING,
    E_URLS_APP_DIRS_NOT_BOOL,
    E_URLS_BACKEND_ENTRY_NOT_DICT,
    E_URLS_BACKEND_MISSING,
    E_URLS_BACKEND_UNKNOWN,
    E_URLS_CONTEXT_PROCESSORS_NOT_A_SEQUENCE,
    E_URLS_CONTEXT_PROCESSORS_NOT_STRINGS,
    E_URLS_DIRS_INVALID,
    E_URLS_DUPLICATE_PARAMETER,
    E_URLS_FRAMEWORK_ROUTES_UNREACHABLE,
    E_URLS_INCLUDE_KWARG_CLASH,
    E_URLS_NO_ROUTER_BACKEND,
    E_URLS_OPTIONS_NOT_DICT,
    E_URLS_OPTIONS_UNKNOWN_KEY,
    E_URLS_PAGES_DIR_MISSING,
    E_URLS_PAGES_DIR_NOT_STRING,
    E_URLS_PATTERN_CONFLICT,
    E_URLS_PATTERN_PARSE_REFUSED,
    E_URLS_RESERVED_SEGMENT,
    E_URLS_REVERSE_NAME_COLLISION,
    E_URLS_ROUTE_VISIBILITY_UNUSABLE,
    E_URLS_ROUTER_FAILED_TO_START,
    E_URLS_ROUTER_LISTING_FAILED,
    W_URLS_MOUNT_WITHOUT_NEXT_URLS,
    W_URLS_NEXT_URLS_UNREAD,
)
from .dispatcher import scan_pages_tree
from .errors import (
    DuplicateURLParameterError,
    ReservedURLParameterError,
    URLParameterError,
)
from .parser import RESERVED_ROUTE_NAMES, default_url_parser
from .scope import scope_view
from .urlconf import NOWHERE, project_mounts, tree_mounts


if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from django.urls import ResolverMatch

    from next.urlconfs import Urlconf
    from next.utils import PageRoot

    from .manager import RouteManager


_PAGE_BACKEND_SETTINGS_KEY = "PAGE_BACKENDS"

_FILE_ROUTER_PAGE_CONFIG_KEYS = frozenset({"BACKEND", *FILE_ROUTER_CONFIG_KEYS})

_NON_FILE_ROUTER_PAGE_CONFIG_KEYS = frozenset({"BACKEND"})


class _CollectedPattern(NamedTuple):
    """One route as the URL checks compare it, and whether its page sits in a group."""

    urlconf: Urlconf
    pattern: str
    url_path: str
    source: str
    parameters: frozenset[str]
    namespace: str
    grouped: bool


class _Collection(NamedTuple):
    """Routes, other collection errors and reserved-segment refusals of one walk."""

    patterns: list[_CollectedPattern]
    errors: list[CheckMessage]
    reserved: list[CheckMessage]


_GROUP_CLASH_HINT = (
    "A route group leaves the URL, so two groups, or a group page and the page of "
    "its parent, serve one URL. Keep one page there, or move the other under a "
    "segment of its own."
)

_RESERVED_SEGMENT_HINT = (
    "Rename the bracket directory. Dependency injection reserves these names: "
    f"{', '.join(sorted(RESERVED_ROUTE_NAMES))}."
)

type _TreeKey = tuple[Path, TreeMount]
"""A tree by its path and one of its addresses."""


def _backend_class(backend_path: str) -> type[PageBackend] | None:
    """Return the router class `backend_path` names, or None when it names none.

    One read answers both whether the entry is valid and whether it is a file router.
    """
    try:
        resolved = import_class_cached(backend_path)
    except ImportError:
        return None
    if isinstance(resolved, type) and issubclass(resolved, PageBackend):
        return resolved
    return None


def _validate_config_structure(config: object, index: int) -> list[CheckMessage]:
    """Validate required keys and types for one `PAGE_BACKENDS` entry."""
    errors: list[CheckMessage] = []

    if not isinstance(config, dict):
        errors.append(
            E_URLS_BACKEND_ENTRY_NOT_DICT.emit(
                f"NEXT_FRAMEWORK['{_PAGE_BACKEND_SETTINGS_KEY}'][{index}] "
                "must be a dictionary.",
                obj=settings,
            )
        )
        return errors

    if "BACKEND" not in config:
        errors.append(
            E_URLS_BACKEND_MISSING.emit(
                f"NEXT_FRAMEWORK['{_PAGE_BACKEND_SETTINGS_KEY}'][{index}] "
                "must specify a BACKEND.",
                obj=settings,
            )
        )

    return errors


def _validate_file_page_backend_fields(
    config: dict[str, Any], index: int
) -> list[CheckMessage]:
    """Validate `DIRS`, `PAGES_DIR`, `APP_DIRS`, `OPTIONS` for the file router."""
    rf_routers = f"NEXT_FRAMEWORK['{_PAGE_BACKEND_SETTINGS_KEY}'][{index}]"
    errors: list[CheckMessage] = []
    errors.extend(_validate_dirs_field(config, rf_routers))
    errors.extend(_validate_pages_dir_field(config, rf_routers))
    errors.extend(_validate_app_dirs_field(config, rf_routers))
    errors.extend(_validate_options_field(config, rf_routers))
    errors.extend(
        errors_for_unknown_keys(
            config, allowed=_FILE_ROUTER_PAGE_CONFIG_KEYS, prefix=rf_routers
        )
    )
    return errors


def _validate_dirs_field(config: dict[str, Any], prefix: str) -> list[CheckMessage]:
    """Validate that `DIRS`, when present, is a sequence of trees and segment names."""
    if "DIRS" not in config:
        return []
    dirs = config["DIRS"]
    if not isinstance(dirs, list | tuple):
        msg = f"{prefix}.DIRS must be a list or a tuple."
        return [E_URLS_DIRS_INVALID.emit(msg, obj=settings)]
    bad = [item for item in dirs if not isinstance(item, str | os.PathLike | None)]
    if bad:
        msg = f"{prefix}.DIRS holds {bad!r}, neither a path nor a segment name."
        return [E_URLS_DIRS_INVALID.emit(msg, obj=settings)]
    hint = "Point it at an existing directory or give a bare name to skip a folder."
    return [
        E_URLS_DIRS_INVALID.emit(
            f"{prefix}.DIRS entry {entry!r} is spelled as a path but names no "
            "directory, so the router reads no tree from it.",
            hint=hint,
            obj=settings,
        )
        for entry in missing_dirs_trees(dirs, resolve_base_dir())
    ]


def _validate_pages_dir_field(
    config: dict[str, Any], prefix: str
) -> list[CheckMessage]:
    """Validate that `PAGES_DIR` is present and a string."""
    if "PAGES_DIR" not in config:
        return [
            E_URLS_PAGES_DIR_MISSING.emit(
                f"{prefix} must specify PAGES_DIR when using FilePageBackend.",
                obj=settings,
            )
        ]
    if not isinstance(config["PAGES_DIR"], str):
        return [
            E_URLS_PAGES_DIR_NOT_STRING.emit(
                f"{prefix}.PAGES_DIR must be a string.", obj=settings
            )
        ]
    return []


def _validate_app_dirs_field(config: dict[str, Any], prefix: str) -> list[CheckMessage]:
    """Validate that `APP_DIRS` is present and a boolean."""
    if "APP_DIRS" not in config:
        return [
            E_URLS_APP_DIRS_MISSING.emit(
                f"{prefix} must specify APP_DIRS when using FilePageBackend.",
                obj=settings,
            )
        ]
    if not isinstance(config["APP_DIRS"], bool):
        return [
            E_URLS_APP_DIRS_NOT_BOOL.emit(
                f"{prefix}.APP_DIRS must be a boolean.", obj=settings
            )
        ]
    return []


def _validate_options_field(config: dict[str, Any], prefix: str) -> list[CheckMessage]:
    """Validate that `OPTIONS`, when present, is a dict naming only known keys."""
    if "OPTIONS" not in config:
        return []
    if not isinstance(config["OPTIONS"], dict):
        return [
            E_URLS_OPTIONS_NOT_DICT.emit(
                f"{prefix}.OPTIONS must be a dictionary.", obj=settings
            )
        ]
    opts = config["OPTIONS"]
    errors = _validate_context_processors(opts, prefix)
    errors.extend(_validate_options_unknown_keys(opts, prefix))
    return errors


def _validate_context_processors(
    opts: dict[str, Any], prefix: str
) -> list[CheckMessage]:
    """Validate the `context_processors` option as a list or a tuple of strings."""
    cp = opts.get("context_processors")
    if cp is None:
        return []
    if not isinstance(cp, list | tuple):
        return [
            E_URLS_CONTEXT_PROCESSORS_NOT_A_SEQUENCE.emit(
                f"{prefix}.OPTIONS['context_processors'] must be a list or a tuple.",
                obj=settings,
            )
        ]
    if any(not isinstance(item, str) for item in cp):
        return [
            E_URLS_CONTEXT_PROCESSORS_NOT_STRINGS.emit(
                f"{prefix}.OPTIONS['context_processors'] must contain only strings.",
                obj=settings,
            )
        ]
    return []


def _validate_options_unknown_keys(
    opts: dict[str, Any], prefix: str
) -> list[CheckMessage]:
    """Report the first `OPTIONS` key that is not `context_processors`."""
    unknown = next((key for key in opts if key != "context_processors"), None)
    if unknown is None:
        return []
    return [
        E_URLS_OPTIONS_UNKNOWN_KEY.emit(
            f"{prefix}.OPTIONS contains unknown key {unknown!r}. "
            "OPTIONS only supports context_processors.",
            obj=settings,
        )
    ]


def _validate_config_fields(config: dict[str, Any], index: int) -> list[CheckMessage]:
    """Validate specific fields of a single page-backend configuration."""
    errors: list[CheckMessage] = []

    backend = config.get("BACKEND")
    if backend is None:
        return errors

    backend_class = _backend_class(str(backend))
    if backend_class is None:
        errors.append(
            E_URLS_BACKEND_UNKNOWN.emit(
                f'NEXT_FRAMEWORK["{_PAGE_BACKEND_SETTINGS_KEY}"][{index}] specifies '
                f'unknown backend "{backend}".',
                obj=settings,
            )
        )
        return errors

    if issubclass(backend_class, FilePageBackend):
        errors.extend(_validate_file_page_backend_fields(config, index))
    else:
        rf = f"NEXT_FRAMEWORK['{_PAGE_BACKEND_SETTINGS_KEY}'][{index}]"
        errors.extend(
            errors_for_unknown_keys(
                config, allowed=_NON_FILE_ROUTER_PAGE_CONFIG_KEYS, prefix=rf
            )
        )

    return errors


@register(NEXT)
def check_next_pages_configuration(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Validate `PAGE_BACKENDS` inside merged `NEXT_FRAMEWORK`.

    A non-dict `NEXT_FRAMEWORK` is `next.conf.E006` elsewhere, so this reads defaults.
    """
    next_pages = next_framework_settings.PAGE_BACKENDS
    if len(next_pages) == 0:
        return [
            E_URLS_NO_ROUTER_BACKEND.emit(
                "NEXT_FRAMEWORK['PAGE_BACKENDS'] must contain at least one "
                "router entry (configure the file router or another backend).",
                obj=settings,
            )
        ]

    errors: list[CheckMessage] = []
    for i, config in enumerate(next_pages):
        errors.extend(_validate_config_structure(config, i))
        if isinstance(config, dict):
            errors.extend(_validate_config_fields(config, i))

    return errors


@register(NEXT)
def check_route_visibility(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report a `ROUTE_VISIBILITY` naming no usable class (`next.urls.E023`)."""
    dotted = next_framework_settings.ROUTE_VISIBILITY
    if not isinstance(dotted, str) or not dotted:
        return []
    problem = instance_problem(dotted, RouteVisibility)
    if problem is None:
        return []
    return [
        E_URLS_ROUTE_VISIBILITY_UNUSABLE.emit(
            f"NEXT_FRAMEWORK['ROUTE_VISIBILITY'] {dotted!r} {problem}, so every "
            "routed document and route table fetch raises ImproperlyConfigured.",
            hint="Name a concrete RouteVisibility subclass that builds without "
            "arguments, such as 'next.urls.PageRuleVisibility'.",
            obj=settings,
        )
    ]


@register(Tags.urls, Tags.templates, NEXT, SEO)
def check_route_manager(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report a router that fails to initialise (`next.urls.E006`), once per check run.

    Router-walking checks skip the failure silently, so this carries every tag they use.
    """
    _route_manager, failures = get_route_manager()
    return [
        E_URLS_ROUTER_FAILED_TO_START.emit(
            f"The routers NEXT_FRAMEWORK['PAGE_BACKENDS'] lists failed to "
            f"initialise: {failure}",
            hint=(
                "Fix the BACKEND path or OPTIONS of the failing entry. Every other "
                "page, URL and SEO check is skipped until the routers load."
            ),
            obj=settings,
        )
        for failure in failures
    ]


@register(Tags.urls, NEXT)
def check_url_patterns(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Collect patterns from routers and flag duplicate Django path strings."""
    route_manager, _init_errors = get_route_manager()
    if route_manager is None:
        return []

    collected = _collect_all_patterns(route_manager)
    errors = list(collected.errors)
    _check_url_conflicts(collected.patterns, errors)
    return errors


@register(Tags.urls, NEXT)
def check_reserved_url_parameters(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Report a bracket segment named after a reserved argument (`next.urls.E022`)."""
    route_manager, _init_errors = get_route_manager()
    if route_manager is None:
        return []
    return _collect_all_patterns(route_manager).reserved


@register(Tags.urls, NEXT)
def check_reverse_name_collisions(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Fail when two distinct routes collapse to the same reverse URL name."""
    errors: list[CheckMessage] = []

    route_manager, _init_errors = get_route_manager()
    if route_manager is None:
        return []

    # Collection errors already surface through check_url_patterns.
    all_patterns = _collect_all_patterns(route_manager).patterns

    # reverse() picks by arguments, so a collision needs name and parameters both.
    grouped: dict[tuple[Urlconf, str, str, frozenset[str]], dict[str, list[str]]] = {}
    for found in all_patterns:
        full_name = next_framework_settings.URL_NAME_TEMPLATE.format(
            name=default_url_parser.prepare_url_name(found.url_path)
        )
        key = (found.urlconf, found.namespace, full_name, found.parameters)
        grouped.setdefault(key, {}).setdefault(found.url_path, []).append(found.source)

    for (urlconf, _namespace, full_name, _signature), routes in grouped.items():
        # One trail from several trees is a `next.urls.E007` path conflict, not this.
        if len(routes) == 1:
            continue
        sources = ", ".join(
            source for route_sources in routes.values() for source in route_sources
        )
        errors.append(
            E_URLS_REVERSE_NAME_COLLISION.emit(
                f"Reverse URL name collision{in_urlconf(urlconf)}: "
                f'"{full_name}" is produced by multiple routes: {sources}. '
                "reverse() resolves only one of them. Rename the conflicting "
                "directories.",
                obj=settings,
            )
        )

    return errors


class _CollectedPatternsMemo:
    """One collection walk shared by the two URL checks of a run.

    The manager is held rather than its `id`, so a later one can never alias it.
    """

    def __init__(self) -> None:
        """Start with no walk on record."""
        self.route_manager: RouteManager | None = None
        self.patterns: list[_CollectedPattern] = []
        self.errors: list[CheckMessage] = []
        self.reserved: list[CheckMessage] = []


_collected_patterns = _CollectedPatternsMemo()


_PROBE_UID = "probe"
"""A form action uid any `<str:uid>` route accepts, so the address resolves as one."""


def _framework_routes() -> tuple[tuple[str, Callable[[], str], frozenset[Any]], ...]:
    """Return the label, reverse call and serving views of each framework endpoint."""
    action_views = frozenset(
        pattern.callback
        for pattern in form_routes_slot.get()
        if pattern.name == URL_NAME_FORM_ACTION
    )
    return (
        ("CSRF token endpoint", csrf_url, frozenset({csrf_view})),
        ("form action endpoint", lambda: reverse_form_action(_PROBE_UID), action_views),
    )


def _view_path(func: Callable[..., Any]) -> str:
    """Return the dotted path of a view, the class of a class-based or callable one."""
    view = getattr(func, "view_class", func)
    if not hasattr(view, "__qualname__"):
        view = type(view)
    return f"{view.__module__}.{view.__qualname__}"


def _answered_by(match: ResolverMatch) -> str:
    """Describe the view of `match`, by its page file when a page answers."""
    page_path = getattr(match.func, "next_page_path", None)
    if page_path is not None:
        return f"the page {page_path} (route {match.route!r})"
    return f"{_view_path(match.func)} (route {match.route!r})"


def _unreachable_routes(where: str) -> Iterator[CheckMessage]:
    """Yield an error per framework endpoint of the active URLconf another view answers.

    `where` names that URLconf.
    """
    for label, address, views in _framework_routes():
        try:
            url = address()
        except NoReverseMatch:
            continue
        try:
            match: ResolverMatch | None = resolve(url)
        except Resolver404:
            match = None
        if match is not None and match.func in views:
            continue
        answered = "nothing" if match is None else _answered_by(match)
        yield E_URLS_FRAMEWORK_ROUTES_UNREACHABLE.emit(
            f"The {label} reverses to {url}, but {where} resolves that "
            f"address to {answered}, so the runtime never reaches the endpoint.",
            hint=(
                "List path('', include('next.urls')) above that pattern in "
                f"{where}, or move the page off that route."
            ),
            obj=settings,
        )


@register(Tags.urls, NEXT)
def check_framework_routes_reachable(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Report a framework endpoint another view answers (`next.urls.E020`).

    It compares views, not URL names, so a project view reusing the name fails.
    """
    errors: list[CheckMessage] = []
    for urlconf in served_urlconfs():
        with active_urlconf(urlconf):
            errors.extend(_unreachable_routes(urlconf_name(urlconf)))
    return errors


def _hides_next_urls(urlconf: Urlconf) -> bool:
    """Return whether `urlconf` routes `next.urls` where the walk of the trees is blind.

    Both endpoints lead `next.urls`, while a project may route one of them by hand.
    """
    if any(at.urlconf == urlconf for at in project_mounts().includes):
        return False
    return {csrf_view, scope_view} <= set(routed_views(urlconf))


@register(Tags.urls, NEXT)
def check_next_urls_in_a_plain_list(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn of `next.urls` inside a lazy pattern sequence (`next.urls.W002`)."""
    return [
        W_URLS_NEXT_URLS_UNREAD.emit(
            f"{where} includes next.urls through a lazy pattern sequence, which the "
            "walk for page trees leaves unread, so the pages of next.urls are missing "
            "there from the sitemap, from manage.py routes and from every check that "
            "judges an address.",
            hint=f"List include('next.urls') in a plain list in {where}.",
            obj=settings,
        )
        for where in map(urlconf_name, filter(_hides_next_urls, served_urlconfs()))
    ]


@register(Tags.urls, NEXT)
def check_mounts_beside_next_urls(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn of a `pages()` tree in a URLconf without `next.urls` (`next.urls.W001`)."""
    mounts = project_mounts()
    complete = {at.urlconf for at in mounts.includes}
    complete.update(filter(_hides_next_urls, served_urlconfs()))
    alone: dict[Urlconf, dict[str, None]] = {}
    for point in mounts.points:
        mount = point.mount
        if mount is not None and point.at.urlconf not in complete:
            call = f"pages({mount.app!r}, {mount.subdir!r})"
            alone.setdefault(point.at.urlconf, {})[call] = None
    return [
        W_URLS_MOUNT_WITHOUT_NEXT_URLS.emit(
            f"{', '.join(calls)} routes pages in {urlconf_name(urlconf)}, which does "
            "not include next.urls, so the form actions, the CSRF token endpoint and "
            "the route table have no address there and a page that renders a form "
            "raises NoReverseMatch.",
            hint=f"Add path('', include('next.urls')) to {urlconf_name(urlconf)}.",
            obj=settings,
        )
        for urlconf, calls in alone.items()
    ]


def reset_collected_patterns_cache(**kwargs: object) -> None:
    """Drop memoised collected patterns so the next check run recollects."""
    _collected_patterns.route_manager = None
    _collected_patterns.patterns = []
    _collected_patterns.errors = []
    _collected_patterns.reserved = []


def _collect_all_patterns(route_manager: RouteManager) -> _Collection:
    """Return the per-run memoised collection, whose lists callers must not mutate."""
    if _collected_patterns.route_manager is not route_manager:
        collection = _collect_all_patterns_uncached(route_manager)
        _collected_patterns.patterns = collection.patterns
        _collected_patterns.errors = collection.errors
        _collected_patterns.reserved = collection.reserved
        _collected_patterns.route_manager = route_manager
    return _Collection(
        _collected_patterns.patterns,
        _collected_patterns.errors,
        _collected_patterns.reserved,
    )


def _collect_all_patterns_uncached(route_manager: RouteManager) -> _Collection:
    """Collect one `_CollectedPattern` per route from every page backend."""
    all_patterns: list[_CollectedPattern] = []
    errors: list[CheckMessage] = []
    reserved: list[CheckMessage] = []
    seen: set[_TreeKey] = set()

    for router in route_manager.backends:
        try:
            _collect_router_patterns(router, all_patterns, errors, reserved, seen)
        except (AttributeError, OSError) as e:
            errors.append(
                E_URLS_ROUTER_LISTING_FAILED.emit(
                    f"{type(router).__name__} failed to list its URL patterns: {e}",
                    hint=WALK_HINT,
                    obj=settings,
                )
            )

    return _Collection(all_patterns, errors, reserved)


def _new_mounts(root: PageRoot, seen: set[_TreeKey]) -> list[TreeMount]:
    """Return the addresses of `root` that `seen` lacks, recording each.

    Two routers report one `pages()` tree, while a tree both route is a true conflict.
    """
    held = seen if root.mounts else set()
    new: list[TreeMount] = []
    for at in tree_mounts(root) or (NOWHERE,):
        if (root.path, at) not in held:
            held.add((root.path, at))
            new.append(at)
    return new


def _collect_router_patterns(
    router: PageBackend,
    all_patterns: list[_CollectedPattern],
    errors: list[CheckMessage],
    reserved: list[CheckMessage],
    seen: set[_TreeKey],
) -> None:
    """Append patterns from every page tree `router` reports, under each address."""
    skip_dir_names = page_tree_skip_names(router)
    for root in get_page_roots(router):
        mounts = _new_mounts(root, seen)
        if not mounts:
            continue
        all_patterns.extend(
            _collect_url_patterns(
                root.path,
                root.label,
                errors,
                skip_dir_names=skip_dir_names,
                mounts=mounts,
                reserved=reserved,
            )
        )


def _check_url_conflicts(
    all_patterns: list[_CollectedPattern], errors: list[CheckMessage]
) -> None:
    """Report an error when several sources give one URLconf the same Django path."""
    routes: dict[tuple[Urlconf, str], list[_CollectedPattern]] = {}
    for collected in all_patterns:
        routes.setdefault((collected.urlconf, collected.pattern), []).append(collected)

    for (urlconf, pattern), clashing in routes.items():
        if len(clashing) > 1:
            sources = ", ".join(collected.source for collected in clashing)
            grouped = any(collected.grouped for collected in clashing)
            errors.append(
                E_URLS_PATTERN_CONFLICT.emit(
                    f'URL pattern conflict{in_urlconf(urlconf)}: "{pattern}" is '
                    f"defined in multiple locations: {sources}",
                    hint=_GROUP_CLASH_HINT if grouped else None,
                    obj=settings,
                )
            )


def _collect_url_patterns(
    pages_path: Path,
    context: str,
    errors: list[CheckMessage],
    skip_dir_names: Iterable[str] = (),
    *,
    mounts: Iterable[TreeMount],
    reserved: list[CheckMessage],
) -> list[_CollectedPattern]:
    """Collect one `_CollectedPattern` per route and address from one pages root.

    It matches the router walk and keys each route from the URLconf root.
    """
    patterns: list[_CollectedPattern] = []

    if not pages_path.exists():
        return patterns

    for url_path, page_file in routed_pages(
        scan_pages_tree(pages_path, skip_dir_names)
    ):
        try:
            django_pattern, parameters = default_url_parser.parse_url_pattern(url_path)
        except URLParameterError as exc:
            refusal = _parameter_refusal_error(exc, url_path, page_file)
            if isinstance(exc, ReservedURLParameterError):
                reserved.append(refusal)
            else:
                errors.append(refusal)
            continue
        relative = page_file.relative_to(pages_path)
        grouped = any(is_route_group(part) for part in relative.parts)
        for at in mounts:
            clash = sorted(at.kwargs.intersection(parameters))
            if clash:
                errors.append(_prefix_clash_error(at, clash, page_file))
                continue
            patterns.append(
                _CollectedPattern(
                    at.urlconf,
                    f"{at.route}{django_pattern}",
                    url_path,
                    f"{context}: {relative}",
                    frozenset(parameters),
                    at.namespace,
                    grouped,
                )
            )

    return patterns


def _prefix_clash_error(
    at: TreeMount, names: list[str], page_file: Path
) -> CheckMessage:
    """Report a page parameter that the include over its tree already passes."""
    return E_URLS_INCLUDE_KWARG_CLASH.emit(
        f"The page {page_file} captures {names}, which the include {at.route!r} of "
        f"its tree{in_urlconf(at.urlconf)} passes already, as a captured or an extra "
        "kwarg, so one value would overwrite the other.",
        hint="Rename the bracket directory, or the kwarg the include passes.",
        obj=str(page_file),
    )


def _parameter_refusal_error(
    exc: URLParameterError, url_path: str, page_file: Path
) -> CheckMessage:
    """Report one parser refusal under the code its own subclass owns."""
    if isinstance(exc, DuplicateURLParameterError):
        # Two wildcards with distinct names raise no duplicate, so use the flagged name.
        names = default_url_parser.duplicate_parameter_names(url_path) or [
            exc.param_name
        ]
        return E_URLS_DUPLICATE_PARAMETER.emit(
            f"URL pattern '{url_path}' has duplicate parameter names: {names}. "
            "Each parameter must have a unique name.",
            obj=str(page_file),
        )
    if isinstance(exc, ReservedURLParameterError):
        return E_URLS_RESERVED_SEGMENT.emit(
            str(exc), hint=_RESERVED_SEGMENT_HINT, obj=str(page_file)
        )
    return E_URLS_PATTERN_PARSE_REFUSED.emit(str(exc), obj=str(page_file))


FRAMEWORK.attach(reset_collected_patterns_cache)


__all__ = [
    "check_mounts_beside_next_urls",
    "check_next_pages_configuration",
    "check_next_urls_in_a_plain_list",
    "check_reserved_url_parameters",
    "check_reverse_name_collisions",
    "check_route_visibility",
    "check_url_patterns",
    "reset_collected_patterns_cache",
]
