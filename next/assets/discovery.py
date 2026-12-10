"""Discover co-located CSS and JS files and the asset lists a module declares.

An asset plan remembers what the disk held, not what the backend answered.
"""

from __future__ import annotations

import logging
import os
import posixpath
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Final, NamedTuple, Protocol, override
from urllib.parse import urlsplit

from next.caches import BoundedCache, Registry
from next.components.modules import load_component_module
from next.conf import next_framework_settings
from next.pages import loaders as pages_loaders
from next.stamps import all_fresh, snapshot
from next.utils import (
    LAYOUT_TEMPLATE,
    MAX_ANCESTOR_WALK_DEPTH,
    is_within,
    resolved_tree,
    template_edits_watched,
)

from .assets import CollectedAsset, default_kinds
from .collector import default_placeholders
from .signals import asset_registered, asset_unresolved


if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from types import ModuleType

    from next.components import ComponentInfo

    from .backends import AssetBackend
    from .collector import AssetCollector


logger = logging.getLogger(__name__)


# Every cache below only bounds a caller that names unbounded paths.

# What identifies the component a plan was built for.
type _ComponentKey = tuple[Path | None, Path | None, str, Path, str]


class FoundAsset(NamedTuple):
    """One co-located file a role directory contributes to a render."""

    source_path: Path
    logical_name: str
    kind: str


class _AssetPlan(NamedTuple):
    """What one page or component contributes, and where it was read from."""

    files: tuple[FoundAsset, ...]
    module_assets: tuple[CollectedAsset, ...]
    directory_mtimes: tuple[tuple[Path, int | None], ...]
    registries: tuple[int, int, int]
    file_mtimes: tuple[tuple[Path, int | None], ...] = ()


def _url_suffix(url: str) -> str:
    """Return the lowercase dot-suffix of a URL path or empty string when absent."""
    return posixpath.splitext(urlsplit(url).path)[1].lower()


def _rel_path_str(child: Path, root: Path) -> str | None:
    """Return the forward-slashed path of `child` relative to resolved `root`."""
    child_str = os.fspath(child)
    root_str = os.fspath(root)
    if child_str == root_str:
        return ""
    prefix = root_str + os.sep
    if not child_str.startswith(prefix):
        return None
    rel = child_str[len(prefix) :]
    if os.sep != "/":  # pragma: no cover
        rel = rel.replace(os.sep, "/")
    return rel


def _directory_mtimes(
    directories: Sequence[Path],
) -> tuple[tuple[Path, int | None], ...]:
    """Snapshot the mtime of every directory a plan is about to read.

    A missing directory records as `None`, so one appearing later rebuilds.
    """
    return tuple((directory, snapshot(directory)) for directory in directories)


def _unwatched_layout_directories(
    chain: Sequence[Path], watched: tuple[tuple[Path, int | None], ...]
) -> tuple[tuple[Path, int | None], ...]:
    """Snapshot the directories of chain layouts the ancestor walk left out.

    A `DIRS` root layout wraps every page without being an ancestor of one.
    """
    seen = {directory for directory, _ in watched}
    return _directory_mtimes(
        [d for d in dict.fromkeys(layout.parent for layout in chain) if d not in seen]
    )


def _resolved_parent(path: Path) -> Path:
    """Return the resolved directory holding `path`, or its own spelling on OSError."""
    parent = path.parent
    try:
        return resolved_tree(parent)
    except OSError:
        return parent


COMPONENTS_NAMESPACE: Final = "components"
"""The first segment of every component asset name, apart from page-tree names."""


def component_directory(info: ComponentInfo) -> Path | None:
    """Return the resolved folder of a component, `None` for one that owns no folder."""
    source = info.template_path or info.module_path
    if info.is_simple or source is None:
        return None
    return _resolved_parent(source)


def _announce_unresolved(reference: str, kind: str, error: Exception) -> None:
    """Send `asset_unresolved` for a reference the backend could not answer."""
    if asset_unresolved.has_listeners(AssetDiscovery):
        asset_unresolved.send(
            sender=AssetDiscovery, reference=reference, kind=kind, error=error
        )


class BackendProvider(Protocol):
    """Contract consumed by the asset discovery layer, `AssetManager` implements it."""

    @property
    def default_backend(self) -> AssetBackend:
        """Return the primary backend used for file registration."""
        raise NotImplementedError

    def page_roots(self) -> PageRootKeys:
        """Return the configured page-tree roots, resolved, with their static keys."""
        raise NotImplementedError


class StemRegistry(Registry):
    """Map discovery role to registered filename stems."""

    def __init__(self) -> None:
        """Seed the registry with the built-in template, layout, and component roles."""
        super().__init__()
        self._roles: dict[str, list[str]] = {}
        self.clear()

    @override
    def clear(self) -> None:
        """Hold the built-in template, layout and component stems alone."""
        self._roles = {role: [role] for role in ("template", "layout", "component")}

    def register(self, role: str, stem: str) -> None:
        """Add a stem under the given role, creating the role when missing."""
        stems = self._roles.setdefault(role, [])
        if stem not in stems:
            stems.append(stem)
            self.changed()

    def stems(self, role: str) -> tuple[str, ...]:
        """Return registered stems for the role in registration order."""
        return tuple(self._roles.get(role, ()))


default_stems: StemRegistry = StemRegistry()


def find_role_files(
    directory: Path, *, logical_name: str, role: str, stems: StemRegistry
) -> list[FoundAsset]:
    """Return the `{stem}{ext}` files that exist in `directory` for the role."""
    found: list[FoundAsset] = []
    for stem in stems.stems(role):
        for kind in default_kinds.kinds():
            suffix = default_kinds.extension(kind)
            candidate = directory / f"{stem}{suffix}"
            if not candidate.exists():
                continue
            source = candidate.resolve() if candidate.is_symlink() else candidate
            found.append(FoundAsset(source, logical_name, kind))
    return found


type PageRootKeys = tuple[tuple[Path, str | None], ...]
"""Resolved page roots, each with the key its co-located assets are named by."""


class PathResolver:
    """Resolve page root and logical names for page, layout, and component paths.

    Discovery and the staticfiles finder share it to agree on logical names.
    """

    def __init__(self, page_roots_provider: Callable[[], PageRootKeys]) -> None:
        """Store the page-roots provider callable consulted on every lookup."""
        self._provider = page_roots_provider
        self._find_page_root_cache: BoundedCache[Path, Path | None] = BoundedCache()

    def page_roots(self) -> PageRootKeys:
        """Return the current page tree roots with their keys from the provider."""
        return self._provider()

    def find_page_root(self, path: Path) -> Path | None:
        """Return the deepest page tree root that contains the path, or None."""
        # Subscript rather than `get`, because a cached `None` is a real answer.
        try:
            return self._find_page_root_cache[path]
        except KeyError:
            pass
        found: Path | None = None
        resolved_parent = path.parent.resolve()
        for root, _key in self.page_roots():
            if resolved_parent.is_relative_to(root) and (
                found is None or len(root.parts) > len(found.parts)
            ):
                found = root
        self._find_page_root_cache[path] = found
        return found

    def root_key(self, page_root: Path) -> str | None:
        """Return the key of a page root, or None when it has none."""
        for root, key in self.page_roots():
            if root is page_root or root == page_root:
                return key
        return None

    def logical_name_for_template(
        self, template_dir: Path, page_root: Path | None
    ) -> str | None:
        """Return the logical URL name for a resolved page template directory.

        A page root with no key names nothing.
        """
        if page_root is None:
            return self._fallback(template_dir)
        key = self.root_key(page_root)
        rel = _rel_path_str(template_dir, page_root)
        if key is None or rel is None:
            return None
        return f"{key}/{rel or 'index'}"

    def logical_name_for_layout(
        self, layout_dir: Path, page_root: Path | None
    ) -> str | None:
        """Return the logical URL name for a resolved layout directory.

        A page root with no key names nothing.
        """
        if page_root is None:
            return f"{self._fallback(layout_dir)}/layout"
        key = self.root_key(page_root)
        rel = _rel_path_str(layout_dir, page_root)
        if key is None or rel is None:
            return None
        return f"{key}/{rel}/layout" if rel else f"{key}/layout"

    def logical_name_for_component(self, info: ComponentInfo) -> str:
        """Return the logical name of a component's assets, keyed by its tree and scope.

        A keyless tree or a global root has no key segment, so E012 reports any clash.
        """
        scope_root = info.resolved_scope_root
        key = next((key for root, key in self.page_roots() if root == scope_root), None)
        parts = (COMPONENTS_NAMESPACE, key, info.scope_relative, info.name)
        return "/".join(part for part in parts if part)

    @staticmethod
    def _fallback(directory: Path) -> str:
        return directory.name or "index"


class AssetDiscovery:
    """Detect co-located asset files and module-level asset list variables."""

    def __init__(
        self,
        provider: BackendProvider,
        *,
        resolver: PathResolver | None = None,
        stems: StemRegistry | None = None,
    ) -> None:
        """Bind the provider and wire optional resolver and stems."""
        self._provider = provider
        self._resolver = resolver or PathResolver(provider.page_roots)
        self._stems = stems or default_stems
        # Settled once because the manager drops the discovery on a settings reload.
        self._cache_plans: bool = bool(next_framework_settings.ASSET_DISCOVERY_CACHE)
        self._page_plan_cache: BoundedCache[Path, _AssetPlan] = BoundedCache()
        self._component_plan_cache: BoundedCache[_ComponentKey, _AssetPlan] = (
            BoundedCache()
        )

    def discover_page_assets(self, file_path: Path, collector: AssetCollector) -> None:
        """Collect layout, template, and module-level assets for a page file."""
        plan = self._planned(
            self._page_plan_cache,
            file_path,
            lambda: self._build_page_asset_plan(file_path),
        )
        self._apply_plan(plan, collector)

    def _registry_generation(self) -> tuple[int, int, int]:
        """Return the generation of every registry a plan reads while it is built.

        Read before the probe, so a registration made during it leaves the plan stale.
        """
        return (
            self._stems.version,
            default_kinds.version,
            default_placeholders.version,
        )

    def _apply_plan(self, plan: _AssetPlan, collector: AssetCollector) -> None:
        """Hand every file the plan found to the backend, then its module assets."""
        for found in plan.files:
            self._register_file(found, collector)
        for asset in plan.module_assets:
            collector.add(asset)

    def _build_page_asset_plan(self, file_path: Path) -> _AssetPlan:
        """Probe every role directory behind `file_path` in one pass."""
        resolved = file_path.resolve()
        registries = self._registry_generation()
        page_root = self._resolver.find_page_root(resolved)
        # Imported before the walk, because the import writes `__pycache__`.
        lists = self._module_lists(pages_loaders.load_python_module_memo(resolved))
        directories = self._watched_directories(resolved)
        stamps = pages_loaders.layout_stamps(file_path, page_root)
        chain = [layout for layout, _ in stamps]
        directories += _unwatched_layout_directories(chain, directories)
        files: list[FoundAsset] = []
        for layout_file in reversed(chain):
            layout_dir = layout_file.parent
            layout_root = self._root_of_layout(layout_dir, page_root)
            if layout_root is None and page_root is not None:
                continue
            name = self._resolver.logical_name_for_layout(layout_dir, layout_root)
            if name is not None:
                files += find_role_files(
                    layout_dir, logical_name=name, role="layout", stems=self._stems
                )
        template_dir = resolved.parent
        name = self._resolver.logical_name_for_template(template_dir, page_root)
        if name is not None:
            files += find_role_files(
                template_dir, logical_name=name, role="template", stems=self._stems
            )
        return _AssetPlan(
            files=tuple(files),
            module_assets=self._module_assets(lists),
            directory_mtimes=directories,
            registries=registries,
            file_mtimes=stamps,
        )

    def _root_of_layout(self, layout_dir: Path, page_root: Path | None) -> Path | None:
        """Return the deepest page tree root holding the resolved `layout_dir`.

        A directory inside the page's own root shares it, so only others are looked up.
        """
        if page_root is not None and is_within(layout_dir, page_root):
            return page_root
        return self._resolver.find_page_root(layout_dir / LAYOUT_TEMPLATE)

    def _planned[K](
        self,
        cache: BoundedCache[K, _AssetPlan],
        key: K,
        build: Callable[[], _AssetPlan],
    ) -> _AssetPlan:
        """Return the plan held under `key`, building one when none is fresh.

        Only a rebuilt plan is written, because a fresh one is already under its key.
        """
        if not self._cache_plans:
            return build()
        plan = cache.get(key)
        if plan is None or self._plan_stale(plan):
            plan = build()
            cache[key] = plan
        return plan

    def _plan_stale(self, plan: _AssetPlan) -> bool:
        """Whether anything the plan was read from has changed since.

        Directory mtimes are stat'd only when the process watches template edits.
        """
        if plan.registries != self._registry_generation():
            return True
        if not template_edits_watched():
            return False
        return not all_fresh(chain(plan.directory_mtimes, plan.file_mtimes))

    def discover_component_assets(
        self, info: ComponentInfo, collector: AssetCollector
    ) -> None:
        """Collect co-located CSS, JS, and module asset lists for a component."""
        directory = component_directory(info)
        if directory is None:
            # A simple component owns no folder, so a plan would only crowd the cache.
            return
        key: _ComponentKey = (
            info.template_path,
            info.module_path,
            info.name,
            info.resolved_scope_root,
            info.scope_relative,
        )
        plan = self._planned(
            self._component_plan_cache,
            key,
            lambda: self._build_component_asset_plan(info, directory),
        )
        self._apply_plan(plan, collector)

    def _build_component_asset_plan(
        self, info: ComponentInfo, component_dir: Path
    ) -> _AssetPlan:
        """Probe the component folder once and note what it was read from."""
        module_path = info.module_path
        registries = self._registry_generation()
        # Imported before the mtimes, because the import writes `__pycache__`.
        module = None if module_path is None else load_component_module(module_path)
        lists = self._module_lists(module)
        directories = [component_dir]
        module_dir = None if module_path is None else _resolved_parent(module_path)
        if module_dir is not None and module_dir != component_dir:
            directories.append(module_dir)
        # Stat before the probe, so a file created in between leaves the plan stale.
        mtimes = _directory_mtimes(directories)
        files = tuple(
            find_role_files(
                component_dir,
                logical_name=self._resolver.logical_name_for_component(info),
                role="component",
                stems=self._stems,
            )
        )
        return _AssetPlan(
            files=files,
            module_assets=self._module_assets(lists),
            directory_mtimes=mtimes,
            registries=registries,
        )

    def _module_lists(self, module: ModuleType | None) -> dict[str, list[str]]:
        """Read the URL list variable named after every registered slot."""
        if module is None:
            return {}
        names = [slot.name for slot in default_placeholders]
        return pages_loaders.module_string_lists(module, names)

    def _module_assets(self, lists: dict[str, list[str]]) -> tuple[CollectedAsset, ...]:
        """Turn every reference the module lists name into a resolved asset."""
        assets: list[CollectedAsset] = []
        for slot_name, urls in lists.items():
            for url in urls:
                asset = self._module_asset(url, slot_name)
                if asset is not None:
                    assets.append(asset)
        return tuple(assets)

    def _module_asset(self, url: str, slot_name: str) -> CollectedAsset | None:
        """Resolve a module-level reference to an asset, or None when it is dropped."""
        suffix = _url_suffix(url)
        if not suffix:
            logger.debug("Module URL %r has no recognised extension", url)
            return None
        kind = default_kinds.kind_for_extension(suffix)
        if kind is None:
            logger.debug("Module URL %r has unregistered extension %r", url, suffix)
            return None
        kind_slot = default_kinds.slot(kind)
        if kind_slot != slot_name:
            logger.debug(
                "Module URL %r maps to kind %r in slot %r, so the %r list dropped it",
                url,
                kind,
                kind_slot,
                slot_name,
            )
            return None
        try:
            resolved = self._provider.default_backend.resolve_url(url)
        except (OSError, ValueError) as e:
            logger.warning(
                "Failed to resolve module asset %r: %s",
                url,
                e,
                extra={"reference": url, "kind": kind},
            )
            _announce_unresolved(url, kind, e)
            return None
        return CollectedAsset(url=resolved, kind=kind)

    def _register_file(self, found: FoundAsset, collector: AssetCollector) -> None:
        """Register a file with the backend and add the result to the collector.

        The signal follows `add`, so a repeated component announces each asset once.
        """
        backend = self._provider.default_backend
        try:
            url = backend.register_file(
                found.source_path, found.logical_name, found.kind
            )
        except (OSError, ValueError) as e:
            logger.warning(
                "Failed to register asset %s as %r: %s",
                found.source_path,
                found.logical_name,
                e,
                extra={"source_path": str(found.source_path), "kind": found.kind},
            )
            _announce_unresolved(str(found.source_path), found.kind, e)
            return
        asset = CollectedAsset(url=url, kind=found.kind, source_path=found.source_path)
        if collector.add(asset):
            asset_registered.send(sender=backend, asset=asset, collector=collector)

    def _watched_directories(
        self, file_path: Path
    ) -> tuple[tuple[Path, int | None], ...]:
        """Walk up from the page directory, outermost first, and stat as it goes.

        Inside a page tree every directory up to the outermost root is watched.
        """
        watched: list[tuple[Path, int | None]] = []
        current_dir = file_path.parent
        outer_root = self._outer_page_root(current_dir)
        for depth in range(MAX_ANCESTOR_WALK_DEPTH):
            # Stat first, so a file created in between leaves the plan stale.
            mtime = snapshot(current_dir)
            if (
                outer_root is not None
                or depth == 0
                or (current_dir / LAYOUT_TEMPLATE).exists()
            ):
                watched.append((current_dir, mtime))
            parent = current_dir.parent
            # The outermost root ends the walk, and so does the filesystem root.
            if current_dir in (outer_root, parent):
                break
            current_dir = parent
        return tuple(reversed(watched))

    def _outer_page_root(self, directory: Path) -> Path | None:
        """Return the outermost page root holding the resolved `directory`, or None.

        A layout between nested roots wraps the page, so its directory is watched too.
        """
        holding = [
            root
            for root, _key in self._resolver.page_roots()
            if directory.is_relative_to(root)
        ]
        return min(holding, key=lambda root: len(root.parts), default=None)
