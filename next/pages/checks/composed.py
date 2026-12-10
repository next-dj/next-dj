"""One compile of the page and component templates, shared by every check of a run."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.template import TemplateDoesNotExist, TemplateSyntaxError

from next import djx
from next.checks.common import RunMemo
from next.components.sources import get_components_manager
from next.discovery import first_visit, get_route_manager, iter_scanned_page_pairs
from next.pages.loaders import load_page_module, serves
from next.pages.manager import page


if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

    from django.template.base import Template

    from next.components.info import ComponentInfo
    from next.urls import PageBackend, RouteManager


_composed_pages: RunMemo[tuple[tuple[Path, Template], ...]] = RunMemo()
_components: RunMemo[tuple[ComponentInfo, ...]] = RunMemo()
_component_templates: RunMemo[dict[Path, Template]] = RunMemo()


def iter_composed_pages() -> Iterator[tuple[Path, Template]]:
    """Yield each page path with its compiled composed template, once per run.

    A compile failure is skipped, since `check_composed_templates_compile` names it.
    """
    route_manager, _errors = get_route_manager()
    if route_manager is None:
        return
    yield from _composed_pages.get(
        route_manager, lambda: tuple(_collect_composed_pages(route_manager))
    )


def _collect_composed_pages(
    route_manager: RouteManager,
) -> Iterator[tuple[Path, Template]]:
    """Walk every router's scanned pages, de-duplicating by resolved path."""
    seen: set[Path] = set()
    for router in route_manager.backends:
        yield from _iter_router_pages(router, seen)


def _iter_router_pages(
    router: PageBackend, seen: set[Path]
) -> Iterator[tuple[Path, Template]]:
    """Yield compiled composed templates for one router's scanned pages."""
    for _url_path, page_path in iter_scanned_page_pairs(router):
        if not first_visit(page_path, seen) or not is_templated(page_path):
            continue
        try:
            template = page.composed_template_for(page_path)
        except (TemplateSyntaxError, TemplateDoesNotExist, OSError, ValueError):
            continue
        yield page_path, template


def is_templated(page_path: Path) -> bool:
    """Whether a routed page composes a template, its own `template` included."""
    module, error = load_page_module(page_path)
    return serves(page_path, module, error) and page.has_template(page_path, module)


def components() -> tuple[ComponentInfo, ...]:
    """Return every component of the listed backends, imported once per check run."""
    return _components.get(get_components_manager(), _collect_components)


def _collect_components() -> tuple[ComponentInfo, ...]:
    infos: list[ComponentInfo] = []
    for backend in get_components_manager().backends:
        backend.import_component_modules()
        infos.extend(backend.iter_components())
    return tuple(infos)


def component_templates() -> Mapping[Path, Template]:
    """Return the compiled template of every component, compiled once per check run.

    A template that fails to read or compile is left out, its own check names it.
    """
    return _component_templates.get(get_components_manager(), _compile_components)


def _compile_components() -> dict[Path, Template]:
    templates: dict[Path, Template] = {}
    for info in components():
        path = info.template_path
        if path is None or path in templates:
            continue
        try:
            templates[path] = djx.Template(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, TemplateSyntaxError):
            continue
    return templates


__all__ = ["component_templates", "components", "is_templated", "iter_composed_pages"]
