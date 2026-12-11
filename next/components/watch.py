"""Read-only discovery of component filesystem paths for autoreload."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from next.diagnostics import BackendReadLog
from next.discovery import (
    components_folder_name_for_watch,
    iter_page_backends_for_watch,
    page_root_paths_for_watch,
)

from .info import paths_from_component_info
from .manager import components_manager
from .scanner import ComponentScanner


if TYPE_CHECKING:
    from .backends import ComponentsBackend
    from .info import ComponentInfo


logger = logging.getLogger(__name__)

# One log for every backend read, so a raising backend reports once per configuration.
_reads = BackendReadLog(logger)


def _roots_of(backend: ComponentsBackend) -> list[Path]:
    """Return the trees one backend reports watching, or none when it cannot.

    A failing third-party backend answers an empty result, never a bad value.
    """
    return _reads.read(
        backend,
        "watched trees",
        lambda: list(backend.watch_roots()),
        valid=lambda roots: all(isinstance(root, Path) for root in roots),
        default=[],
    )


def component_watch_roots() -> list[Path]:
    """Return every tree the loaded components backends report watching.

    The one reader of `watch_roots`, so every consumer sees a backend fail alike.
    """
    return [
        root for backend in components_manager.backends for root in _roots_of(backend)
    ]


def _infos_under_one_pages_root(
    scanner: ComponentScanner, comp_name: str, root: Path
) -> list[ComponentInfo]:
    """Gather the components under one pages tree root."""
    result: list[ComponentInfo] = []
    try:
        for path in root.glob(f"**/{comp_name}"):
            if not path.is_dir():
                continue
            try:
                rel_parent = path.parent.relative_to(root)
            except ValueError:
                continue
            scope_relative = "/".join(rel_parent.parts) if rel_parent.parts else ""
            result.extend(scanner.scan_directory(path, root, scope_relative))
    except OSError as e:
        logger.debug("Cannot scan %s for component dirs %s: %s", root, comp_name, e)
    return result


def _infos_under_page_trees(scanner: ComponentScanner) -> list[ComponentInfo]:
    """Collect the components of page backends without mutating registries."""
    result: list[ComponentInfo] = []
    for backend in iter_page_backends_for_watch():
        comp_name = components_folder_name_for_watch(backend)
        if comp_name is None:
            continue
        for root in page_root_paths_for_watch(backend):
            result += _infos_under_one_pages_root(scanner, comp_name, root)
    return result


def _infos_from_backend_dirs(scanner: ComponentScanner) -> list[ComponentInfo]:
    """Collect the components of the trees each components backend reports watching."""
    result: list[ComponentInfo] = []
    for root in component_watch_roots():
        try:
            result.extend(scanner.scan_directory(root, root, ""))
        except OSError as e:
            logger.debug("Cannot scan component root %s: %s", root, e)
    return result


def _info_order(info: ComponentInfo) -> tuple[str, str, str, str, str]:
    """Return the sort key that orders components the same in every process."""
    return (
        str(info.resolved_scope_root),
        info.scope_relative,
        info.name,
        str(info.template_path or ""),
        str(info.module_path or ""),
    )


def get_component_infos_for_watch() -> list[ComponentInfo]:
    """Return every component on disk in a stable order, page trees and backend trees.

    A scanner of its own keeps both the component and the router registries still.
    """
    scanner = ComponentScanner()
    found = _infos_under_page_trees(scanner) + _infos_from_backend_dirs(scanner)
    return sorted(found, key=_info_order)


def refresh_component_files() -> bool:
    """Swap in the boundary files every components backend finds on disk now.

    The development watcher calls it per tick, so a render never stats those files.
    """
    changed = False
    for backend in components_manager.backends:
        changed = backend.refresh_files() or changed
    return changed


def get_component_paths_for_watch() -> set[Path]:
    """Return filesystem paths that matter for the dev component reloader."""
    return {
        path
        for info in get_component_infos_for_watch()
        for path in paths_from_component_info(info)
    }


__all__ = [
    "component_watch_roots",
    "get_component_infos_for_watch",
    "get_component_paths_for_watch",
    "refresh_component_files",
]
