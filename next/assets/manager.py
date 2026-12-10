"""Coordinate asset backends, asset discovery, and the page-root cache."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Final, cast, override

from django.contrib.staticfiles.storage import staticfiles_storage

from next.backends import BackendListManager, backend_entries, load_backends
from next.caches import FRAMEWORK, ROUTES, SETTINGS, Lazy
from next.conf import import_class_cached, next_framework_settings
from next.diagnostics import Capture, FailureLog, isolated_build, mark_degraded
from next.discovery import get_page_root_keys_for_watch

from .assets import with_version
from .backends import DEFAULT_ASSET_BACKEND, AssetBackend
from .collector import AssetCollector
from .discovery import AssetDiscovery, PageRootKeys, PathResolver
from .inject import PlaceholderInjector
from .runtime import (
    CHUNK_STATIC_PATHS,
    LISTED_CHUNK_KEYS,
    NEXT_JS_STATIC_PATH,
    OPTIONAL_CHUNK_KEYS,
    NextScriptBuilder,
    ScriptInjectionPolicy,
)
from .signals import asset_backend_loaded


if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from django.http import HttpRequest

    from next.components import ComponentInfo

    from .collector import DedupStrategy, JsContextPolicy


logger = logging.getLogger(__name__)

_failures = FailureLog(logger)

_HELD_BUILDER: Final = "held script builder"
"""The failure key under which a reused fallback script builder is logged."""

_HELD_BACKENDS: Final = "held asset backends"
"""The failure key under which a reused fallback backend list is logged."""


def _reused(key: str, message: str, *args: object) -> None:
    """Mark the render degraded and log the reused fallback at the `FailureLog` rate."""
    mark_degraded()
    _failures.warn(key, message, *args)


def _isolated[T](key: str, build: Callable[[], T]) -> tuple[T, bool]:
    """Return what `build` returns and whether it contained a failure.

    A failed build starts the quiet period of `key`, so its cause is not logged twice.
    """
    value, failed = isolated_build(build)
    if failed:
        _failures.first_failure(key)
    return value, failed


def _bundle_url(path: str) -> str | None:
    """Return the storage URL of a runtime bundle, `None` when the storage lacks it."""
    with _failures.guard(
        path,
        "The static files storage has no %s, so pages render without it. Build the "
        "client runtime and run collectstatic.",
        path,
        catch=(ValueError,),
    ):
        return str(staticfiles_storage.url(path))
    return None


def _chunk_url(path: str) -> str | None:
    """Return the storage URL of a lazy chunk, `None` when the storage lacks it."""
    capture = Capture((ValueError,))
    with capture:
        return str(staticfiles_storage.url(path))
    return None


def _script_builder(url: str | None, options: dict[str, object]) -> NextScriptBuilder:
    """Build the script builder, using `auto` when the configured policy is unknown.

    Without a runtime URL the policy is `disabled`, since no tag could load the runtime.
    """
    if url is None:
        options = {**options, "policy": ScriptInjectionPolicy.DISABLED}
    with _failures.guard(
        "policy",
        "NEXT_JS_OPTIONS['policy'] names no injection policy, so 'auto' applies. "
        "Write 'auto', 'manual' or 'disabled'.",
        catch=(ValueError,),
    ):
        return NextScriptBuilder.from_options(url or "", options)
    return NextScriptBuilder.from_options(
        url or "", {**options, "policy": ScriptInjectionPolicy.AUTO}
    )


def _rewrites_asset_urls(backend: AssetBackend) -> bool:
    """Report whether the backend replaces the identity `asset_url` hook.

    Checked on the instance, so a rewrite assigned in `__init__` counts.
    """
    return getattr(backend.asset_url, "__func__", None) is not AssetBackend.asset_url


def _project_asset_version() -> str | None:
    """Return the version every asset URL carries, or None when none is configured."""
    version = next_framework_settings.ASSET_VERSION
    return str(version) if version else None


def _load_asset_backends() -> list[AssetBackend]:
    """Load `ASSET_BACKENDS`, falling back to staticfiles when no entry loads."""
    return load_backends(
        backend_entries("ASSET_BACKENDS"),
        base=AssetBackend,
        default=DEFAULT_ASSET_BACKEND,
        signal=asset_backend_loaded,
    ) or load_backends(
        [{}],
        base=AssetBackend,
        default=DEFAULT_ASSET_BACKEND,
        signal=asset_backend_loaded,
    )


class AssetManager(BackendListManager[AssetBackend]):
    """Coordinate asset backends, asset discovery, and the placeholder injector."""

    def __init__(self) -> None:
        """Initialise empty backend and discovery caches, loaded lazily."""
        super().__init__()
        self._discovery: AssetDiscovery | None = None
        self._cached_page_roots: PageRootKeys | None = None
        self._script_builder: tuple[NextScriptBuilder, bool] | None = None
        self._chunk_urls: dict[str, str | None] = {}
        self._listed: dict[frozenset[str], tuple[tuple[str, str], ...]] = {}
        self._dedup_factory: Callable[[], DedupStrategy] | None = None
        self._js_policy_factory: Callable[[], JsContextPolicy] | None = None
        self._rewrites_urls: bool = False
        self._backends_degraded: bool = False
        self._asset_version: str | None = None
        self._injector = PlaceholderInjector(self)

    @property
    def backends(self) -> tuple[AssetBackend, ...]:
        """Return the configured backends in consultation order."""
        self._ensure_backends()
        return tuple(self._backends)

    @property
    def default_backend(self) -> AssetBackend:
        """Return the first configured backend used for file registration.

        A list shaped by a contained failure marks every render reading it degraded.
        """
        self._ensure_backends()
        if self._backends_degraded:
            _reused(
                _HELD_BACKENDS,
                "The asset backend list still holds a default in place of a failing "
                "ASSET_BACKENDS entry or tag template, so every page that reads it is "
                "marked degraded. The error logged when the list was loaded names the "
                "cause.",
            )
        return self._backends[0]

    @property
    def discovery(self) -> AssetDiscovery:
        """Return the shared asset discovery instance."""
        if self._discovery is None:
            self._discovery = AssetDiscovery(
                self, resolver=PathResolver(self.page_roots)
            )
        return self._discovery

    def discover_page_assets(self, file_path: Path, collector: AssetCollector) -> None:
        """Forward page asset discovery to the shared discovery instance."""
        self._ensure_backends()
        self.discovery.discover_page_assets(file_path, collector)

    def discover_component_assets(
        self, info: ComponentInfo, collector: AssetCollector
    ) -> None:
        """Forward component asset discovery to the shared discovery instance."""
        self._ensure_backends()
        self.discovery.discover_component_assets(info, collector)

    def inject(
        self,
        html: str,
        collector: AssetCollector,
        *,
        page_path: Path | None = None,
        request: HttpRequest | None = None,
    ) -> str:
        """Replace every registered placeholder token with rendered tags."""
        return self._injector.inject(
            html, collector, page_path=page_path, request=request
        )

    def asset_url(
        self, url: str, *, request: HttpRequest | None = None, version: object = None
    ) -> str:
        """Return an already-resolved asset URL as the pipeline renders it.

        A caller-supplied version replaces the project one for that URL alone.
        """
        self._ensure_backends()
        if version is None:
            version = self._asset_version
        if not self._rewrites_urls and version is None:
            return url
        if self._rewrites_urls:
            url = self._backends[0].asset_url(url, request=request)
        return with_version(url, version)

    @property
    def rewrites_urls(self) -> bool:
        """Return whether `asset_url` asks the backend, which may answer per request."""
        self._ensure_backends()
        return self._rewrites_urls

    def resolve_url(self, reference: str) -> str:
        """Return the public URL an authored asset reference names.

        Every registration point asks here, so a name and a co-located file agree.
        """
        return self.default_backend.resolve_url(reference)

    def script_builder(self) -> NextScriptBuilder:
        """Return the builder holding the runtime URL and the tag templates.

        A builder shaped by a contained failure marks every render using it degraded.
        """
        held = self._script_builder
        if held is None:
            options = next_framework_settings.NEXT_JS_OPTIONS
            held = self._script_builder = _isolated(
                _HELD_BUILDER,
                lambda: _script_builder(_bundle_url(NEXT_JS_STATIC_PATH), options),
            )
        builder, failed = held
        if failed:
            _reused(
                _HELD_BUILDER,
                "The script builder still holds a default in place of a failing "
                "NEXT_JS_OPTIONS entry or the missing %s, so every page that uses it "
                "is marked degraded. The error logged when it was built names the "
                "cause.",
                NEXT_JS_STATIC_PATH,
            )
        return builder

    def chunk_url(self, name: str) -> str | None:
        """Return the URL of the lazy bundle `name`, resolved once per storage.

        A missing bundle logs a warning here and is the deploy check `next.assets.W011`.
        """
        path = CHUNK_STATIC_PATHS[name]
        if name not in self._chunk_urls:
            self._chunk_urls[name] = _chunk_url(path)
        url = self._chunk_urls[name]
        if url is None:
            _failures.warn(
                path,
                "The static files storage has no %s, so the runtime cannot load it. "
                "Build the client runtime and run collectstatic.",
                path,
            )
        return url

    def listed_chunks(self, enabled: frozenset[str]) -> tuple[tuple[str, str], ...]:
        """Return the name and storage URL of each chunk `$chunks` lists.

        An optional chunk is listed once `enabled` names it. Held once every chunk
        resolves, so a missing one still warns on each page.
        """
        listed = self._listed.get(enabled)
        if listed is not None:
            return listed
        names = [
            name
            for name in LISTED_CHUNK_KEYS
            if name in enabled or name not in OPTIONAL_CHUNK_KEYS
        ]
        found = [(name, self.chunk_url(name)) for name in names]
        listed = tuple((name, url) for name, url in found if url is not None)
        if len(listed) == len(found):
            self._listed[enabled] = listed
        return listed

    @override
    def reload(self) -> None:
        """Rebuild the backend list from merged framework settings.

        The load is marked last, so a thread that sees it reads the derived state too.
        """
        self._discovery = None
        self._cached_page_roots = None
        self._script_builder = None
        self._chunk_urls = {}
        self._listed = {}
        self._dedup_factory = None
        self._js_policy_factory = None
        self._backends, self._backends_degraded = _isolated(
            _HELD_BACKENDS, _load_asset_backends
        )
        self._asset_version = _project_asset_version()
        self._resolve_collector_strategies()
        self._mark_loaded()

    def _resolve_collector_strategies(self) -> None:
        """Read the pipeline-level facts the first backend settles for a render."""
        backend = self._backends[0]
        self._rewrites_urls = _rewrites_asset_urls(backend)
        options = dict(backend.config.get("OPTIONS") or {})
        dedup_path = options.get("DEDUP_STRATEGY")
        policy_path = options.get("JS_CONTEXT_POLICY")
        self._dedup_factory = (
            cast("Callable[[], DedupStrategy]", import_class_cached(str(dedup_path)))
            if dedup_path
            else None
        )
        self._js_policy_factory = (
            cast("Callable[[], JsContextPolicy]", import_class_cached(str(policy_path)))
            if policy_path
            else None
        )

    def create_collector(self) -> AssetCollector:
        """Return a new collector, from the swapped-in factory when a test set one."""
        factory = collector_factory.peek()
        return self.build_collector() if factory is None else factory()

    def build_collector(self) -> AssetCollector:
        """Build a new `AssetCollector` wired with configured strategies."""
        self._ensure_backends()
        dedup = self._dedup_factory() if self._dedup_factory is not None else None
        policy = (
            self._js_policy_factory() if self._js_policy_factory is not None else None
        )
        return AssetCollector(
            dedup=dedup, js_context_policy=policy, bundle_url=self.chunk_url
        )

    def forget_backend_urls(self) -> None:
        """Tell every loaded backend the storage behind its URLs was rebuilt.

        The script builder and the discovery are dropped too, both hold resolved URLs.
        """
        self._script_builder = None
        self._chunk_urls = {}
        self._listed = {}
        self._discovery = None
        for backend in self._backends:
            backend.forget_urls()

    def page_roots(self) -> PageRootKeys:
        """Return absolute page-tree roots and their keys from the page backends.

        Taken already resolved, as the watch layer spells them, so no lookup repeats it.
        """
        if self._cached_page_roots is None:
            self._cached_page_roots = tuple(get_page_root_keys_for_watch())
        return self._cached_page_roots

    def forget_page_roots(self) -> None:
        """Read the page trees again, dropping what was derived from the old ones."""
        self._cached_page_roots = None
        self._discovery = None


class CollectorFactory:
    """Where every render's collector comes from, the manager's own build by default.

    It outlives the manager, so a swapped factory holds across a settings reload.
    """

    __slots__ = ("_factory",)

    def __init__(self) -> None:
        """Start with no factory swapped in."""
        self._factory: Callable[[], AssetCollector] | None = None

    def peek(self) -> Callable[[], AssetCollector] | None:
        """Return the swapped-in factory, `None` while the manager builds."""
        return self._factory

    def swap(
        self, factory: Callable[[], AssetCollector] | None
    ) -> Callable[[], AssetCollector] | None:
        """Put `factory` in place and return the one it replaced."""
        previous, self._factory = self._factory, factory
        return previous


collector_factory: Final = CollectorFactory()
"""The port every `AssetManager.create_collector` reads before it builds."""


_MANAGER: Final[Lazy[AssetManager]] = Lazy(AssetManager, depends=(FRAMEWORK,))

get_asset_manager: Final = _MANAGER.get
"""Return the process-wide asset manager, built on first read and after a reload."""


def collect_component_assets(
    info: ComponentInfo, collector: AssetCollector | None
) -> None:
    """Discover a composite component's co-located assets into the collector.

    A simple component or a missing collector returns before the manager is built.
    """
    if collector is None or info.is_simple:
        return
    get_asset_manager().discover_component_assets(info, collector)


def reset_asset_manager() -> None:
    """Drop the asset manager so the next access rebuilds it."""
    _MANAGER.forget()


def forget_manager_page_roots(**kwargs: object) -> None:
    """Tell the default manager that a router reload changed the page roots.

    A manager not built yet reads them on first use, so nothing is built to invalidate.
    """
    manager = _MANAGER.peek()
    if manager is not None:
        manager.forget_page_roots()


def forget_manager_backend_urls(**kwargs: object) -> None:
    """Tell the default manager that the staticfiles storage was rebuilt.

    A manager not built yet holds no backend or memo, so nothing is built to invalidate.
    """
    manager = _MANAGER.peek()
    if manager is not None:
        manager.forget_backend_urls()


SETTINGS.attach(forget_manager_page_roots)
SETTINGS.attach(forget_manager_backend_urls)
ROUTES.attach(forget_manager_page_roots)
