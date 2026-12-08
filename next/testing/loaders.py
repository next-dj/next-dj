"""Eager page-module loader used in tests.

`eager_load_pages` imports every `page.py` under a directory so registrations exist.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final

from next.components import ComponentModuleImportError, components_manager
from next.components.modules import last_load_error
from next.discovery import (
    get_route_manager,
    iter_page_tree_component_folders,
    reset_route_manager_cache,
)
from next.pages.loaders import PAGE_MODULE, load_page_module, reset_module_memo


if TYPE_CHECKING:
    from types import ModuleType


COMPONENT_MODULE: Final = "component.py"


def eager_load_pages(base_dir: Path | str) -> list[Path]:
    """Import every `page.py` under `base_dir` and return loaded paths.

    Each file runs through the loader a request uses, so a repeat call executes nothing.
    """
    directory = Path(base_dir).resolve()
    if not directory.is_dir():
        msg = f"Pages directory not found: {directory}"
        raise FileNotFoundError(msg)
    loaded: list[Path] = []
    for page_file in sorted(directory.rglob(PAGE_MODULE)):
        _module, error = load_page_module(page_file)
        if error is not None:
            raise error
        loaded.append(page_file)
    return loaded


def reset_loaded_pages() -> None:
    """Drop the loaded page modules so the next call executes every file again.

    The page scan goes too, so the next registration lookup runs every page again.
    """
    reset_module_memo()
    reset_route_manager_cache()


def _page_module(file_path: Path) -> ModuleType:
    """Return the module the page loader runs for `file_path`, raising its error."""
    module, error = load_page_module(file_path)
    if error is not None:
        raise error
    if module is None:
        msg = f"Page module not found: {file_path}"
        raise FileNotFoundError(msg)
    return module


def _component_module(file_path: Path) -> ModuleType:
    """Return the module a component render runs for `file_path`, raising its error."""
    if not file_path.is_file():
        msg = f"Component module not found: {file_path}"
        raise FileNotFoundError(msg)
    module = components_manager.module(file_path)
    if module is None:
        raise ComponentModuleImportError(file_path) from last_load_error(file_path)
    return module


def loaded_module(path: Path | str) -> ModuleType:
    """Return the module the framework loaded from a `page.py` or a `component.py`.

    A test reads the module a request runs, so the file never executes under a new name.
    """
    file_path = Path(path).resolve()
    if file_path.name == PAGE_MODULE:
        return _page_module(file_path)
    if file_path.name == COMPONENT_MODULE:
        return _component_module(file_path)
    msg = f"{file_path} is neither a {PAGE_MODULE} nor a {COMPONENT_MODULE}"
    raise ValueError(msg)


def _register_page_tree_components() -> None:
    """Register the components folder of every configured page tree.

    A live registry holds only what a request walked, so renders before one miss them.
    """
    route_manager, _errors = get_route_manager()
    if route_manager is None:
        return
    for router in route_manager.backends:
        for folder, tree_root, scope_trail in iter_page_tree_component_folders(router):
            components_manager.register_router_walk_folder(
                folder, tree_root, scope_trail
            )


def eager_load_components() -> None:
    """Import every registered `component.py` so decorators register before tests."""
    _register_page_tree_components()
    for backend in components_manager.backends:
        backend.discover()
        # Running the module top level is its own capability, not `discover`'s.
        backend.import_component_modules()


__all__ = [
    "COMPONENT_MODULE",
    "eager_load_components",
    "eager_load_pages",
    "loaded_module",
    "reset_loaded_pages",
]
