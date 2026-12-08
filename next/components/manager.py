"""`ComponentsManager` and the settings hooks that invalidate its caches."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast, override

from next.backends import (
    BackendListManager,
    backend_entries,
    load_backends,
    resolve_setting_class,
)
from next.caches import FRAMEWORK

from .backends import _DEFAULT_BACKEND_PATH, ComponentsBackend
from .modules import load_component_module
from .renderers import (
    CachedComponentTemplateLoader,
    ComponentRenderer,
    ComponentTemplateLoader,
    CompositeComponentRenderer,
    SimpleComponentRenderer,
)
from .signals import component_backend_loaded


if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path
    from types import ModuleType

    from .info import ComponentInfo


def _configured_template_loader_class() -> type[ComponentTemplateLoader]:
    """Return the class named by `NEXT_FRAMEWORK["COMPONENT_TEMPLATE_LOADER"]`."""
    return resolve_setting_class(
        "COMPONENT_TEMPLATE_LOADER",
        base=ComponentTemplateLoader,
        # The import helper would hit a half-initialised `next.components` package.
        shipped=CachedComponentTemplateLoader,
        base_path="next.components.ComponentTemplateLoader",
    )


class ComponentsManager(BackendListManager[ComponentsBackend]):
    """Loads backends from settings and merges name resolution across them."""

    def __init__(self) -> None:
        """Prepare an empty backend list and load settings on first access."""
        super().__init__()
        self._walk_registered_folders: set[Path] = set()
        self._template_loader: ComponentTemplateLoader | None = None
        self._component_renderer: ComponentRenderer | None = None

    def _ensure_render_pipeline(self) -> None:
        if self._component_renderer is not None:
            return

        # Read here, not per render, because a settings reload drops the pipeline whole.
        tl = _configured_template_loader_class()()
        self._template_loader = tl
        simple = SimpleComponentRenderer(tl)
        composite = CompositeComponentRenderer(tl)
        self._component_renderer = ComponentRenderer([composite, simple])

    def forget_render_pipeline(self) -> None:
        """Drop the template loader and the renderer, rebuilt on next access."""
        self._template_loader = None
        self._component_renderer = None

    def module(self, path: Path) -> ModuleType | None:
        """Return the module discovery and the render executed from `path`.

        `None` stands for a file whose import failed, which `last_load_error` names.
        """
        return load_component_module(path)

    @property
    def template_loader(self) -> ComponentTemplateLoader:
        """Return the shared `ComponentTemplateLoader` used for template reads."""
        self._ensure_render_pipeline()
        return cast("ComponentTemplateLoader", self._template_loader)

    def clear_template_caches(self) -> None:
        """Drop compiled component templates without rebuilding the pipeline.

        Outside `DEBUG` the loader never rechecks a source rewritten on disk.
        """
        self.template_loader.clear()

    @property
    def component_renderer(self) -> ComponentRenderer:
        """Return the active `ComponentRenderer` with the configured strategies."""
        self._ensure_render_pipeline()
        return cast("ComponentRenderer", self._component_renderer)

    def reset(self) -> None:
        """Drop cached backends and the render pipeline, rebuilt on next access."""
        self.forget_render_pipeline()
        self._backends = []
        self._walk_registered_folders.clear()
        self._loaded = False

    @override
    def reload(self, *, notify: bool = True) -> None:
        """Rebuild the backends from the current `NEXT_FRAMEWORK` settings.

        The render pipeline and router-walk claims go too. `notify=False` stays silent.
        """
        self.reset()
        self._backends = load_backends(
            backend_entries("COMPONENT_BACKENDS"),
            base=ComponentsBackend,
            default=_DEFAULT_BACKEND_PATH,
            signal=component_backend_loaded if notify else None,
        )
        self._mark_loaded()

    @property
    def backends(self) -> tuple[ComponentsBackend, ...]:
        """Return the configured backends in consultation order."""
        self._ensure_backends()
        return tuple(self._backends)

    def _claim_router_walk_folder(self, folder: Path) -> bool:
        """Return True the first time a router-walk folder is claimed.

        Owns the dedup set, so a repeated walk registers a folder's components once.
        """
        key = folder.resolve()
        if key in self._walk_registered_folders:
            return False
        self._walk_registered_folders.add(key)
        return True

    def register_router_walk_folder(
        self, folder: Path, pages_root: Path, scope_relative: str
    ) -> None:
        """Register components for one folder discovered during a page-tree walk.

        The first backend whose `register_walked_folder` claims the folder owns it.
        """
        # Backends first, as loading them clears the claim set.
        self._ensure_backends()
        if not self._claim_router_walk_folder(folder):
            return
        for backend in self._backends:
            if backend.register_walked_folder(folder, pages_root, scope_relative):
                return

    def get_component(self, name: str, template_path: Path) -> ComponentInfo | None:
        """Return the first non-`None` match from configured backends."""
        self._ensure_backends()
        for backend in self._backends:
            info = backend.get_component(name, template_path)
            if info is not None:
                return info
        return None

    def collect_visible_components(
        self, template_path: Path
    ) -> Mapping[str, ComponentInfo]:
        """Merge visible names across backends so the first wins on duplicates."""
        self._ensure_backends()
        merged: dict[str, ComponentInfo] = {}
        for backend in self._backends:
            for name, info in backend.collect_visible_components(template_path).items():
                if name not in merged:
                    merged[name] = info
        return merged


components_manager = ComponentsManager()


def register_components_folder_from_router_walk(
    folder: Path, pages_root: Path, scope_relative: str
) -> None:
    """Register components for one folder into the live components manager."""
    components_manager.register_router_walk_folder(folder, pages_root, scope_relative)


def forget_render_pipeline(*, setting: str, **kwargs: object) -> None:
    """Drop the render pipeline when Django reports a `TEMPLATES` change.

    A compiled template pins its engine, and `settings_reloaded` skips `TEMPLATES`.
    """
    if setting == "TEMPLATES":
        components_manager.forget_render_pipeline()


FRAMEWORK.attach(components_manager.reset)


__all__ = [
    "ComponentsManager",
    "components_manager",
    "register_components_folder_from_router_walk",
]
