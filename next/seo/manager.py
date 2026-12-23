"""The façade over the sitemap backends, the page trees and the robots module."""

from __future__ import annotations

import hashlib
import importlib
import logging
from collections.abc import Mapping, Sequence
from dataclasses import fields, is_dataclass
from typing import TYPE_CHECKING, Any, Final, Literal, TypeGuard, override

from django.urls import clear_url_caches
from django.utils.functional import Promise

from next.backends import BackendListManager, load_backends
from next.caches import FRAMEWORK, ROUTES
from next.conf.defaults import DEFAULTS
from next.conf.scopes import scope_setting
from next.conf.sentinels import UNSET, Unset
from next.conf.settings import next_framework_settings
from next.diagnostics import FailureLog
from next.site.config import site_closed_to_crawlers, site_config
from next.urls.manager import SEO_ROUTES
from next.utils import template_edits_watched

from .backends import SitemapBackend, backend_path, shortest_cache
from .discovery import SOURCE_NAMES, BrokenSource, mounted_roots, page_tree_roots
from .registry import sitemap_items_registry
from .robots import RobotsSource, load_robots, module_file
from .signals import sitemap_backend_loaded


if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

    from django.contrib.sitemaps import Sitemap
    from django.http import HttpRequest

    from next.pages.responses import CacheControl
    from next.urlconfs import Urlconf

    from .discovery import SeoRoot


logger = logging.getLogger(__name__)
_failures = FailureLog(logger)

SEO_SCOPE: Final = "SEO"
SITEMAP_BACKENDS: Final = "SITEMAP_BACKENDS"
ROBOTS: Final = "ROBOTS"
SEO_KEYS: Final = frozenset(DEFAULTS[SEO_SCOPE])
"""The keys a `NEXT_FRAMEWORK["SEO"]` mapping may carry."""

_DEFAULT_ENTRIES: Final[list[Mapping[str, Any]]] = DEFAULTS[SEO_SCOPE][SITEMAP_BACKENDS]
_DEFAULT_BACKEND: Final = str(_DEFAULT_ENTRIES[0]["BACKEND"])
_FINGERPRINT_WIDTH: Final = 12

BACKEND_ENTRIES: Final = "a list or a tuple of mappings, one per backend"
"""The shape `SITEMAP_BACKENDS` takes, as its reader and its check word it."""

ROBOTS_VALUE: Final = "a dotted module path or None"
"""The shape `ROBOTS` takes, as its reader and its check word it."""


def valid_backend_entries(value: object) -> TypeGuard[Sequence[Mapping[str, Any]]]:
    """Whether a `SITEMAP_BACKENDS` value is a list or a tuple of mappings."""
    return isinstance(value, list | tuple) and all(
        isinstance(entry, Mapping) for entry in value
    )


def sitemap_backend_entries() -> Sequence[Mapping[str, Any]]:
    """Return the `SITEMAP_BACKENDS` entries, refusing a value of another shape."""
    return scope_setting(
        SEO_SCOPE, SITEMAP_BACKENDS, valid_backend_entries, BACKEND_ENTRIES
    )


def valid_robots(value: object) -> TypeGuard[str | None]:
    """Whether a `ROBOTS` value is `None` or a non-empty dotted module path."""
    return value is None or (isinstance(value, str) and bool(value))


def robots_setting() -> str | None:
    """Return the dotted path `ROBOTS` names, refusing a value of another shape."""
    return scope_setting(SEO_SCOPE, ROBOTS, valid_robots, ROBOTS_VALUE)


def _robots_file() -> Path | None:
    """Return the file of the robots module without importing it, or `None`.

    A parent package that raises leaves the file out, as its route answers 503.
    """
    dotted = robots_setting()
    if dotted is None:
        return None
    try:
        return module_file(dotted)
    except Exception:
        logger.exception(
            "Finding the robots module %s raised, so the SEO cache keys leave its "
            "file out",
            dotted,
        )
        return None


def _source_bytes(paths: Iterable[Path | None]) -> bytes:
    """Return the bytes of every source file, empty for one that is absent."""
    chunks: list[bytes] = []
    for path in paths:
        try:
            chunks.append(b"" if path is None else path.read_bytes())
        except OSError:
            chunks.append(b"")
    return b"\0".join(chunks)


def _spelled_collection(value: object) -> str | None:
    """Return the stable text of a collection, `None` for any other value.

    A mapping or a set is sorted, and a list or a tuple keeps its order.
    """
    if isinstance(value, Mapping):
        pairs = (f"{stable_repr(key)}:{stable_repr(val)}" for key, val in value.items())
        return "{" + ",".join(sorted(pairs)) + "}"
    if isinstance(value, set | frozenset):
        return "{" + ",".join(sorted(map(stable_repr, value))) + "}"
    if isinstance(value, list | tuple):
        return "[" + ",".join(map(stable_repr, value)) + "]"
    return None


def stable_repr(value: object) -> str:
    """Return a representation of `value` that is identical in every process.

    It sorts collections, names callables by dotted path and evaluates lazy strings.
    """
    if isinstance(value, Promise):
        return repr(str(value))
    spelled = _spelled_collection(value)
    if spelled is not None:
        return spelled
    if is_dataclass(value) and not isinstance(value, type):
        named = {field.name: getattr(value, field.name) for field in fields(value)}
        return type(value).__qualname__ + stable_repr(named)
    if callable(value):
        owner = value if hasattr(value, "__qualname__") else type(value)
        return f"{owner.__module__}.{owner.__qualname__}"
    return repr(value)


def _serves(backend: SitemapBackend, urlconf: Urlconf | None) -> bool:
    """Whether `backend` serves, an exception counting as serving once contained.

    It runs outside any view, so even an `Http404` is contained during URL resolution. A
    URLconf narrows the answer of `serves()`, by which the route is mounted.
    """
    path = backend_path(backend)
    with _failures.guard(
        (path, "serves"),
        "%s.serves() raised, so /sitemap.xml stays mounted and answers 503 while its "
        "sections fail too. Make serves() return without raising.",
        path,
        pass_through=(),
    ):
        return bool(
            backend.serves() and (urlconf is None or backend.serves_in(urlconf))
        )
    return True


class SeoManager(BackendListManager[SitemapBackend]):
    """Load the sitemap backends and memoise the robots module."""

    def __init__(self) -> None:
        """Create the manager with no backend loaded and no source discovered."""
        super().__init__()
        self._robots: RobotsSource | Literal[Unset.UNSET] | None = UNSET
        self._fingerprint: str | None = None

    @property
    def version(self) -> int:
        """Return the SEO routes version, which every reset changes."""
        return SEO_ROUTES.version

    @override
    def reload(self) -> None:
        """Rebuild the backends from `SEO["SITEMAP_BACKENDS"]`."""
        self._backends = load_backends(
            sitemap_backend_entries(),
            base=SitemapBackend,
            default=_DEFAULT_BACKEND,
            signal=sitemap_backend_loaded,
        )
        self._mark_loaded()

    @property
    def backends(self) -> tuple[SitemapBackend, ...]:
        """Return the loaded backends in the order their sections merge."""
        self._ensure_backends()
        return tuple(self._backends)

    def reset(self, **kwargs: object) -> None:
        """Clear the backends and every discovered source, and change the version.

        The mounted routes depend on the sources, so the URL caches are cleared too.
        """
        with self._lock:
            SEO_ROUTES.move()
            self._backends = []
            self._loaded = False
            self._robots = UNSET
            self._fingerprint = None
        clear_url_caches()

    def refresh(self) -> None:
        """Reset the sources under `DEBUG` once a `sitemap.py` or a failed import moved.

        An imported robots module sits in `sys.modules`, where the autoreloader watches.
        """
        if template_edits_watched() and (
            self._robots_stale() or any(root.stale() for root in self.roots())
        ):
            self.reset()

    def _robots_stale(self) -> bool:
        """Whether a failed robots source would load differently now.

        A module the import system did not find is loaded again on every call.
        """
        held = self._robots
        if not isinstance(held, BrokenSource):
            return False
        if held.cause is not None:
            return held.stale()
        importlib.invalidate_caches()
        dotted = robots_setting()
        return dotted is not None and load_robots(dotted) != held

    def roots(self) -> tuple[SeoRoot, ...]:
        """Return every routed page tree with its `sitemap.py` loaded."""
        return page_tree_roots()

    def serves_sitemap(self, urlconf: Urlconf | None = None) -> bool:
        """Whether a backend has sections for `urlconf`, or for any, which mounts them.

        A raising backend fails under `DEBUG` or `STRICT_LOADING`, else it answers 503.
        """
        return any(_serves(backend, urlconf) for backend in self.backends)

    def broken_sitemap(self, urlconf: Urlconf | None) -> BrokenSource | None:
        """Return the first `sitemap.py` in `urlconf` that failed to import, or `None`.

        One broken tree makes the whole sitemap answer 404, so no partial one is served.
        """
        return next(
            (
                BrokenSource(tree.root.sitemap_path)
                for tree in mounted_roots(self.roots(), urlconf)
                if tree.root.sitemap is not None and tree.root.sitemap.module is None
            ),
            None,
        )

    def sections(self, request: HttpRequest | None) -> dict[str, Sitemap[Any]]:
        """Return the sections of every backend, keeping the first for a shared name.

        A site closed to crawlers lists none, and one only `DEBUG` closes lists them.
        """
        if site_closed_to_crawlers(request):
            return {}
        merged: dict[str, Sitemap[Any]] = {}
        for backend in self.backends:
            try:
                sections = backend.sections(request)
            except Exception as exc:
                exc.add_note(f"Raised by {backend_path(backend)}.sections().")
                raise
            for name, section in sections.items():
                merged.setdefault(name, section)
        return merged

    def cache_control(self) -> CacheControl | None:
        """Return the shortest cache control a backend declares, or `None`.

        No-store takes precedence, since a shared copy would expose that backend.
        """
        return shortest_cache(backend.cache_control() for backend in self.backends)

    def serves_robots(self) -> bool:
        """Whether `SEO["ROBOTS"]` names a module, which mounts `/robots.txt`."""
        return robots_setting() is not None

    def robots_source(self) -> RobotsSource | None:
        """Return the `/robots.txt` source `SEO["ROBOTS"]` names, or `None`.

        A source loaded while a reset happens is returned but not memoised.
        """
        held = self._robots
        if held is not UNSET:
            return held
        version = self.version
        dotted = robots_setting()
        found = None if dotted is None else load_robots(dotted)
        if self.version == version:
            self._robots = found
        return found

    def fingerprint(self) -> str:
        """Return a digest of the sources and the settings the SEO responses read.

        It prefixes the cache keys, so a response cached before an edit is never served.
        """
        held = self._fingerprint
        if held is not None:
            return held
        version = self.version
        paths = [root.path / name for root in self.roots() for name in SOURCE_NAMES]
        digest = hashlib.sha256(_source_bytes([*paths, _robots_file()]))
        digest.update(stable_repr(getattr(next_framework_settings, SEO_SCOPE)).encode())
        digest.update(stable_repr(site_config()).encode())
        held = digest.hexdigest()[:_FINGERPRINT_WIDTH]
        if self.version == version:
            self._fingerprint = held
        return held


seo_manager = SeoManager()


def reset_seo_sources() -> None:
    """Clear the discovered SEO sources and every `@sitemap.items` registration."""
    seo_manager.reset()
    sitemap_items_registry.reset()


FRAMEWORK.attach(seo_manager.reset)
ROUTES.attach(seo_manager.reset)


__all__ = [
    "BACKEND_ENTRIES",
    "ROBOTS",
    "ROBOTS_VALUE",
    "SEO_KEYS",
    "SEO_SCOPE",
    "SITEMAP_BACKENDS",
    "SeoManager",
    "reset_seo_sources",
    "robots_setting",
    "seo_manager",
    "sitemap_backend_entries",
    "stable_repr",
    "valid_backend_entries",
    "valid_robots",
]
