from __future__ import annotations

import copy
import sys
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

from django.contrib.staticfiles.storage import StaticFilesStorage

from next.assets import default_kinds, default_placeholders
from next.assets.discovery import default_stems
from next.components.info import ComponentInfo
from next.deps import provider_registry
from next.deps.resolver import _RESOLVER, current_resolver
from tests.support.backends import TEST_ROOT_KEY
from tests.support.components import write_colocated_component_assets
from tests.support.helpers import next_framework_settings_stand_in


if TYPE_CHECKING:
    from collections.abc import (
        Callable,
        Generator,
        Iterable,
        Mapping,
        Set as AbstractSet,
    )

    import pytest


@contextmanager
def restored_provider_registry() -> Generator[None, None, None]:
    """Put the provider registry and the singleton's provider list back afterwards.

    A provider class declared in a test registers for the whole process.
    """
    classes = list(provider_registry)
    held = current_resolver()
    head = list(held._head)
    tail = list(held._tail)
    auto = list(held._auto)
    suppressed = set(held._suppressed)
    try:
        yield
    finally:
        provider_registry.replace(classes)
        held._head[:] = head
        held._tail[:] = tail
        held._auto[:] = auto
        held._suppressed = suppressed
        held._registry_seen = -1
        held._rebuild()


@contextmanager
def restored_resolver() -> Generator[None, None, None]:
    """Restore the resolver singleton, so no swap outlives the block."""
    original = current_resolver()
    try:
        yield
    finally:
        _RESOLVER.put(original)


@contextmanager
def bound_dependency(
    name: str, provider: Callable[..., object]
) -> Generator[None, None, None]:
    """Bind `Depends(name)` on the singleton to `provider` itself for the block.

    `override_dependency` wraps a value in a lambda, hiding the callable a test counts.
    """
    resolver = current_resolver()
    previous = resolver.get_dependency(name)
    resolver.register_dependency(name, provider)
    try:
        yield
    finally:
        if previous is None:
            resolver.unregister_dependency(name)
        else:
            resolver.register_dependency(name, previous)


@contextmanager
def restored_asset_registries() -> Generator[None, None, None]:
    """Put the stem, kind, and slot registries back the way the body found them.

    An asset plan's generation check compares against them, so the restore is a change.
    """
    registries = (default_stems, default_kinds, default_placeholders)
    saved = [copy.deepcopy(registry.__dict__) for registry in registries]
    try:
        yield
    finally:
        for registry, state in zip(registries, saved, strict=True):
            registry.__dict__.clear()
            registry.__dict__.update(state)
            registry.changed()


def _scanned_components(
    sources: AbstractSet[Path], pages: Iterable[Path | tuple[Path, str | None]]
) -> list[ComponentInfo]:
    """Return the component a scan finds behind each source, scoped to its page tree.

    A source outside every page tree scans as a global component of its parent.
    """
    roots = [root[0] if isinstance(root, tuple) else root for root in pages]
    infos: list[ComponentInfo] = []
    for source in sorted(sources):
        folder = source.parent
        root = next((r for r in roots if folder.is_relative_to(r)), None)
        scope_root = folder.parent if root is None else root
        relative = (
            folder.parent.parent.relative_to(scope_root).as_posix() if root else ""
        )
        infos.append(
            ComponentInfo(
                name=folder.name,
                scope_root=scope_root,
                scope_relative="" if relative == "." else relative,
                template_path=source if source.suffix == ".djx" else None,
                module_path=source if source.suffix == ".py" else None,
                is_simple=False,
            )
        )
    return infos


@contextmanager
def patched_watch_sources(
    *,
    pages: Iterable[Path | tuple[Path, str | None]] = (),
    templates: AbstractSet[Path] = frozenset(),
    layouts: AbstractSet[Path] = frozenset(),
    components: AbstractSet[Path] = frozenset(),
) -> Generator[None, None, None]:
    """Answer the four watch seams `next.assets.finders` reads from one call.

    An unpatched seam leaks the real project tree into the caller's assertions.
    """
    write_colocated_component_assets(components)
    with (
        patch(
            "next.assets.finders.get_page_root_keys_for_watch",
            return_value=[
                root if isinstance(root, tuple) else (root, TEST_ROOT_KEY)
                for root in pages
            ],
        ),
        patch(
            "next.assets.finders.get_template_djx_paths_for_watch",
            return_value=set(templates),
        ),
        patch(
            "next.assets.finders.get_layout_djx_paths_for_watch",
            return_value=set(layouts),
        ),
        patch(
            "next.assets.finders.get_component_infos_for_watch",
            return_value=_scanned_components(components, pages),
        ),
    ):
        yield


@contextmanager
def importable_dir(directory: Path) -> Generator[None, None, None]:
    """Put `directory` on `sys.path` and drop the modules imported from it.

    A library first imported inside the block stays, so its classes keep one identity.
    """
    before = set(sys.modules)
    root = str(directory)
    sys.path.insert(0, root)
    try:
        yield
    finally:
        sys.path.remove(root)
        for name in set(sys.modules) - before:
            if _imported_from(sys.modules[name], root):
                del sys.modules[name]


def _imported_from(module: object, root: str) -> bool:
    """Whether a module or package was loaded from a file under `root`."""
    file = getattr(module, "__file__", None)
    locations = [file] if file else list(getattr(module, "__path__", ()))
    return any(Path(location).is_relative_to(root) for location in locations)


# Every checks submodule binds `get_route_manager` at import, so patch each module.
PAGES_ROUTER_MANAGER_TARGETS: tuple[str, ...] = (
    "next.pages.checks.branches.get_route_manager",
    "next.pages.checks.composed.get_route_manager",
    "next.pages.checks.contexts.get_route_manager",
    "next.pages.checks.layouts.get_route_manager",
    "next.pages.checks.metadata.pages.get_route_manager",
    "next.pages.checks.modules.get_route_manager",
    "next.pages.checks.structure.get_route_manager",
)
PARTIAL_ROUTER_MANAGER_TARGETS: tuple[str, ...] = (
    "next.pages.checks.composed.get_route_manager",
    "next.partial.checks.templates.get_route_manager",
)
URLS_ROUTER_MANAGER_TARGETS: tuple[str, ...] = ("next.urls.checks.get_route_manager",)


@contextmanager
def patched_route_manager(
    *targets: str, manager: MagicMock
) -> Generator[None, None, None]:
    """Answer `get_route_manager` with `manager` at each named binding."""
    with ExitStack() as stack:
        for target in targets:
            stack.enter_context(patch(target, return_value=(manager, [])))
        yield


@contextmanager
def patch_checks_route_manager(
    *, pages_directory: Path
) -> Generator[tuple[MagicMock, MagicMock, MagicMock], None, None]:
    """Point the check seams at one real pages directory through a stub manager."""
    mock_mgr = MagicMock()
    mock_router = MagicMock()
    mock_mgr.backends = (mock_router,)
    mock_router.components_folder_name.return_value = None
    with (
        patched_route_manager(
            *PAGES_ROUTER_MANAGER_TARGETS,
            *URLS_ROUTER_MANAGER_TARGETS,
            manager=mock_mgr,
        ),
        patch(
            "next.discovery.get_pages_directories", return_value=[pages_directory]
        ) as mock_get_pages_dirs,
    ):
        yield mock_mgr, mock_router, mock_get_pages_dirs


@contextmanager
def patch_checks_route_manager_with_routers(
    *, routers: list[object]
) -> Generator[MagicMock, None, None]:
    """Patch `get_route_manager` so the manager exposes the given routers list."""
    mock_mgr = MagicMock()
    mock_mgr.backends = tuple(routers)
    with patched_route_manager(
        *PAGES_ROUTER_MANAGER_TARGETS,
        *PARTIAL_ROUTER_MANAGER_TARGETS,
        *URLS_ROUTER_MANAGER_TARGETS,
        manager=mock_mgr,
    ):
        yield mock_mgr


@contextmanager
def patch_checks_components_manager(
    *fake_backends, module: str = "next.components.checks"
) -> Generator[MagicMock, None, None]:
    """Patch settings and `ComponentsManager` with fake backends in a check module."""
    mock_ns = next_framework_settings_stand_in(
        COMPONENT_BACKENDS=[
            {
                "BACKEND": "next.components.FileComponentsBackend",
                "DIRS": [],
                "COMPONENTS_DIR": "_components",
            }
        ]
    )
    mock_manager = MagicMock()
    mock_manager.backends = tuple(fake_backends)
    with (
        patch(f"{module}.next_framework_settings", mock_ns),
        patch(f"{module}.get_components_manager", return_value=mock_manager),
    ):
        yield mock_manager


@contextmanager
def static_names_resolved_by(
    urls: Mapping[str, str],
) -> Generator[MagicMock, None, None]:
    """Answer `staticfiles_storage.url` from a mapping and miss like a manifest does.

    An unlisted name raises the manifest's `ValueError`, patched on the class.
    """

    def resolve(name: str) -> str:
        if name not in urls:
            msg = f"The file '{name}' could not be found"
            raise ValueError(msg)
        return urls[name]

    with patch.object(StaticFilesStorage, "url", side_effect=resolve) as url:
        yield url


@dataclass(frozen=True, slots=True)
class RecordedCall:
    """One call a `record_calls` spy saw, with what the real callable returned."""

    args: tuple[object, ...]
    kwargs: dict[str, object]
    result: object


def record_calls(
    monkeypatch: pytest.MonkeyPatch, target: object, name: str
) -> list[RecordedCall]:
    """Record each call to `target.name` for the rest of the test, forwarding it on."""
    calls: list[RecordedCall] = []
    original = getattr(target, name)

    def recording(*args: object, **kwargs: object) -> object:
        result = original(*args, **kwargs)
        calls.append(RecordedCall(args, kwargs, result))
        return result

    monkeypatch.setattr(target, name, recording)
    return calls
