"""Route manager, lazy urlpatterns sequence, and settings-reload wiring."""

from __future__ import annotations

import itertools
import threading
from typing import TYPE_CHECKING, Any, Final, override

from django.urls import URLPattern, URLResolver, clear_url_caches, path
from django.urls.resolvers import RoutePattern

from next.backends import (
    BackendListManager,
    backend_entries,
    load_backends,
    resolve_setting_class,
)
from next.caches import FRAMEWORK, ROUTES, SERIALS, KeyedMemo, Source, lock
from next.csrf import CSRF_URL_NAME, csrf_view
from next.forms.manager import form_action_manager
from next.intercept import intercepts
from next.pages.manager.patterns import fit_page_caches
from next.ports import seo_routes_slot

from .backends import PageBackend
from .resolver import TrieURLResolver
from .scope import SCOPE_URL_NAME, scope_view
from .signals import page_backend_loaded, routes_reloaded
from .urlconf import APP_NAME, MountedPatterns


if TYPE_CHECKING:
    from collections.abc import Generator, Sequence


type VersionToken = tuple[int, int, int]
type Patterns = list[URLPattern | URLResolver]


SEO_ROUTES: Final = Source("seo routes")
"""Moves when the SEO routes slot binds and on every reset of the SEO sources.

Its version is a plain attribute, so reading the version token makes no port call.
"""


class RouteManager(BackendListManager[PageBackend]):
    """Load `PageBackend` instances from `NEXT_FRAMEWORK` and iterate them."""

    def __init__(self) -> None:
        """Empty backend list until the first load."""
        super().__init__()
        self._version = SERIALS.draw()
        self._config_cache: list[dict[str, Any]] | None = None
        self._building_thread: int | None = None
        self._read_early = False

    @property
    def version(self) -> int:
        """Cache token for the lazy urlpatterns concat, moved by `reload()`.

        The token is drawn process-wide, so a second manager never reuses a number.
        """
        return self._version

    def _bump(self) -> None:
        self._version = SERIALS.draw()

    @override
    def _reentered(self) -> bool:
        """Whether this thread is building the backends, which a read must not redo.

        It notes the read, as a cache may keep what it saw of the unfinished list.
        """
        if self._building_thread != threading.get_ident():
            return False
        self._read_early = True
        return True

    @property
    def backends(self) -> tuple[PageBackend, ...]:
        """Return the loaded backends in routing order, loading on first read.

        The returned tuple is a snapshot detached from the live list.
        """
        self._ensure_backends()
        return tuple(self._backends)

    @override
    def __repr__(self) -> str:
        """Debug representation with backend count and load state.

        It reports raw state, so a debugger neither rebuilds routes nor sends signals.
        """
        return (
            f"<{self.__class__.__name__} backends={len(self._backends)} "
            f"loaded={self._loaded}>"
        )

    def __iter__(self) -> Generator[URLPattern | URLResolver, None, None]:
        """All patterns from each backend, loading config on first use.

        Iteration yields patterns, so the manager offers no `len` or indexing.
        """
        for _backend, pattern in self.owned():
            yield pattern

    def owned(self) -> Generator[tuple[PageBackend, URLPattern | URLResolver]]:
        """Each pattern of each backend beside the backend that built it."""
        self._ensure_backends()
        for backend in self._backends:
            for pattern in backend.generate_urls():
                yield backend, pattern

    @override
    def reload(self, *, notify: bool = True) -> None:
        """Rebuild backends from `PAGE_BACKENDS` and notify listeners.

        It clears the URL caches and sends both signals unless `notify=False`.
        """
        self._build(notify=notify, moved=notify)

    @override
    def _load(self) -> None:
        """Build the backends for the first read, which moves no route anyone read.

        A backend or receiver that reads the routes inside the build makes it a reload.
        """
        self._build(notify=True, moved=False)

    def _build(self, *, notify: bool, moved: bool) -> None:
        """Publish fresh backends, `moved` dropping what was read off the last ones."""
        with self._lock:
            self._config_cache = None

            # Recorded for the whole build, so a backend reading the manager is served.
            self._building_thread = threading.get_ident()
            try:
                built = load_backends(
                    self._get_next_pages_config(),
                    base=PageBackend,
                    signal=page_backend_loaded if notify else None,
                )
            finally:
                self._building_thread = None

            # One-step publish, so a mid-build read never sees a partial list.
            self._backends = built
            moved = moved or (notify and self._read_early)
            # Moved with the clear, so a walk that sees the new token sees both.
            if moved:
                self._read_early = False
                intercepts.clear()
            self._bump()
            # Set before the signal, so a receiver reading `backends` stays out.
            self._loaded = True
            if moved:
                clear_url_caches()
                ROUTES.move()
                routes_reloaded.send(sender=type(self))

    def _get_next_pages_config(self) -> list[dict[str, Any]]:
        """Router entries from `PAGE_BACKENDS`, read once per load."""
        if self._config_cache is None:
            self._config_cache = backend_entries("PAGE_BACKENDS")
        return self._config_cache


route_manager = RouteManager()


def reload_router_settings(**kwargs: object) -> None:
    """Rebuild the page backends on a framework settings reload."""
    route_manager.reload()


# `BASE_DIR` places the relative `DIRS` roots and names the static key of each.
_ROUTED_SETTINGS = frozenset({"BASE_DIR", "INSTALLED_APPS", "ROOT_URLCONF"})


def reload_app_routers(*, setting: str, **kwargs: object) -> None:
    """Rebuild the routers when the apps, the URLconf or `BASE_DIR` behind them move.

    The rebuild bumps the version behind the lazy patterns and clears the URL caches.
    """
    if setting in _ROUTED_SETTINGS:
        route_manager.reload()


def _no_builds(_version: int) -> dict[object, Patterns]:
    """Start the record of a router version with no build on it."""
    return {}


class _RoutedPages:
    """The page patterns each URL build of one router version mounts, sized together.

    `next.urls` and each `pages()` tree build apart, and the caches must hold them all.
    """

    def __init__(self) -> None:
        """Start with no build on record."""
        self._builds: KeyedMemo[int, dict[object, Patterns]] = KeyedMemo(depends=())
        self._lock = lock()

    def builds(self) -> dict[object, Patterns]:
        """Return the patterns of each build of the router version in force."""
        return self._builds.get(route_manager.version, _no_builds)

    def fit(self, build: object, patterns: Patterns) -> None:
        """Record the patterns of one build and size the page caches by every build."""
        with self._lock:
            builds = self.builds()
            builds[build] = patterns
            fit_page_caches(itertools.chain.from_iterable(builds.values()))


routed_pages = _RoutedPages()


_CSRF_PATTERN = path("_next/csrf/", csrf_view, name=CSRF_URL_NAME)
"""The endpoint the runtime fetches a CSRF token from when the page HTML omits it."""

_SCOPE_PATTERN = path("_next/routes/<str:digest>/", scope_view, name=SCOPE_URL_NAME)
"""The endpoint the client router fetches the route table from, named by its digest."""

_ENDPOINTS = (_CSRF_PATTERN, _SCOPE_PATTERN)
"""The framework endpoints ahead of every form action and page."""


class _LazyUrlPatterns(MountedPatterns):
    """Defer expanding CSRF, form, router and SEO patterns until first use."""

    def __init__(self) -> None:
        """Empty cache until the first pattern build."""
        self._cache: tuple[VersionToken, list[URLPattern | URLResolver]] | None = None
        self._owners: dict[int, PageBackend] = {}

    def version_token(self) -> VersionToken:
        """Return the router, form-action and SEO route versions keying caches."""
        return (route_manager.version, form_action_manager.version, SEO_ROUTES.version)

    @override
    def _patterns(self) -> list[URLPattern | URLResolver]:
        cache = self._cache
        if cache is not None and cache[0] == self.version_token():
            return cache[1]
        seo_routes = seo_routes_slot.peek()
        # Pages expand first, since loading a page module registers its form actions.
        owned = list(route_manager.owned())
        pages = [pattern for _backend, pattern in owned]
        self._owners = {id(pattern): backend for backend, pattern in owned}
        routed_pages.fit(app_name, pages)
        patterns: list[URLPattern | URLResolver] = [
            *_ENDPOINTS,
            *form_action_manager,
            *pages,
            *(() if seo_routes is None else seo_routes.patterns()),
        ]
        if seo_routes is None:
            # Before `ready()` binds the port the list is incomplete and stays uncached.
            return patterns
        # Versions are read after the build, since pages can bump the forms version.
        self._cache = (self.version_token(), patterns)
        return patterns

    @override
    def owner(self, entry: URLPattern | URLResolver) -> PageBackend | None:
        """Return the page backend whose patterns this list built `entry` from."""
        return self._owners.get(id(entry))


def build_url_resolver(
    patterns: Sequence[URLPattern | URLResolver] | None = None,
) -> URLResolver:
    """Instantiate the resolver class named by `NEXT_FRAMEWORK["URL_RESOLVER"]`.

    It wraps the `next.urls` patterns unless a `pages()` tree hands its own.
    """
    cls = resolve_setting_class(
        "URL_RESOLVER",
        base=URLResolver,
        # The import helper would hit a half-initialised `next.urls` at this point.
        shipped=TrieURLResolver,
        base_path="django.urls.resolvers.URLResolver",
    )
    return cls(RoutePattern(""), _LazyUrlPatterns() if patterns is None else patterns)


class _LazyResolverSlot(MountedPatterns):
    """Hold the outer resolver in one slot and build it on first read.

    Building at import would read `NEXT_FRAMEWORK` before Django settings are set.
    """

    def __init__(self) -> None:
        """Empty slot until the first resolver build."""
        self._slot: tuple[URLPattern | URLResolver, ...] = ()

    def reset(self) -> None:
        """Drop the built resolver so the next read rebuilds it from settings."""
        self._slot = ()

    @override
    def _patterns(self) -> tuple[URLPattern | URLResolver, ...]:
        slot = self._slot
        if not slot:
            slot = self._slot = (build_url_resolver(),)
        return slot

    @override
    def __len__(self) -> int:
        return 1


app_name = APP_NAME
urlpatterns = _LazyResolverSlot()
FRAMEWORK.attach(urlpatterns.reset)


__all__ = [
    "SEO_ROUTES",
    "RouteManager",
    "app_name",
    "route_manager",
    "routed_pages",
    "urlpatterns",
]
