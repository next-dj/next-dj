"""System checks for the placeholder, document shell and root marker of layouts."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.core.checks import CheckMessage, Tags

from next.checks import NEXT, register
from next.checks.common import first_visit, get_route_manager, iter_scanned_page_pairs
from next.components.sources import get_components_manager
from next.pages.codes import (
    E_LAYOUT_ROOT_MARKER_MISPLACED,
    W_LAYOUT_DOCUMENT_NESTED,
    W_LAYOUT_MARKER_STRAY,
    W_LAYOUT_PLACEHOLDER_MISSING,
    W_LAYOUT_PLACEHOLDER_REPEATED,
)
from next.pages.loaders import layout_chain, layout_root_scan, template_source
from next.pages.placeholder import (
    PLACEHOLDER,
    PLACEHOLDER_OPEN,
    ROOT_MARKER,
    opens_html_document,
    placeholder_spans,
    scan_root,
)


if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from next.urls import PageBackend, RouteManager


def _missing_placeholder_warning(layout_file: Path) -> CheckMessage:
    """Build the `next.pages.W001` report for a layout that holds no placeholder."""
    return W_LAYOUT_PLACEHOLDER_MISSING.emit(
        f"Layout file {layout_file} carries no {PLACEHOLDER} placeholder, so "
        "composition drops the layout and the pages under it render without its "
        f"markup. Add {PLACEHOLDER} where the page body belongs, or the paired "
        f"{PLACEHOLDER_OPEN} form whose body is the fallback.",
        obj=str(layout_file),
    )


def _repeated_placeholder_warning(layout_file: Path, found: int) -> CheckMessage:
    """Build `next.pages.W005` for a layout that holds several placeholders."""
    return W_LAYOUT_PLACEHOLDER_REPEATED.emit(
        f"Layout file {layout_file} carries {found} {PLACEHOLDER} placeholders. "
        "Composition fills the first one and every other renders its own fallback "
        "instead of the page, so keep exactly one.",
        obj=str(layout_file),
    )


def _misplaced_marker_error(layout_file: Path) -> CheckMessage:
    """Build `next.pages.E042` for a root marker the layout does not honor."""
    return E_LAYOUT_ROOT_MARKER_MISPLACED.emit(
        f"Layout file {layout_file} carries a {ROOT_MARKER} marker that is not the "
        "first tag after the optional load tags and comments, or is repeated. "
        "Composition ignores it, so the layout is no root. Keep one marker and "
        "move it to the top of the file.",
        obj=str(layout_file),
    )


def _nested_document_warning(layout_file: Path, *, misplaced: bool) -> CheckMessage:
    """Build `next.pages.W021` for a layout shell nested in an outer layout."""
    reason = (
        f" Its {ROOT_MARKER} marker is ignored, see next.pages.E042."
        if misplaced
        else ""
    )
    return W_LAYOUT_DOCUMENT_NESTED.emit(
        f"Layout file {layout_file} writes an <html> element while a layout further "
        "out wraps it, so the page renders two documents. Open the layout with "
        f"{ROOT_MARKER} to make it the root of its chain.{reason}",
        obj=str(layout_file),
    )


def _stray_marker_warning(source: Path, kind: str) -> CheckMessage:
    """Build the `next.pages.W022` report for a marker outside any `layout.djx`."""
    return W_LAYOUT_MARKER_STRAY.emit(
        f"{kind} {source} carries a {ROOT_MARKER} marker, which only a layout.djx "
        "reads, so it has no effect. Move it to the layout that owns the document "
        "shell.",
        obj=str(source),
    )


def _check_layout_file(layout_file: Path) -> list[CheckMessage]:
    """Report a `layout.djx` placeholder, root marker and nested document mistakes."""
    content = template_source(layout_file)
    root = layout_root_scan(layout_file)
    if content is None or root is None:
        return []
    messages: list[CheckMessage] = []
    found = len(placeholder_spans(content))
    if found == 0:
        messages.append(_missing_placeholder_warning(layout_file))
    elif found > 1:
        messages.append(_repeated_placeholder_warning(layout_file, found))
    misplaced = bool(root.markers) and not root.is_root
    if misplaced:
        messages.append(_misplaced_marker_error(layout_file))
    if (
        not root.is_root
        and opens_html_document(content)
        and len(layout_chain(layout_file)) > 1
    ):
        messages.append(_nested_document_warning(layout_file, misplaced=misplaced))
    return messages


def _scanned_pages(route_manager: RouteManager) -> Iterator[Path]:
    """Yield the `page.py` of every page every router scans."""
    for router in route_manager.backends:
        yield from _router_pages(router)


def _router_pages(router: PageBackend) -> Iterator[Path]:
    """Yield the `page.py` of every page one router scans."""
    for _url_path, page_path in iter_scanned_page_pairs(router):
        yield page_path


def iter_layout_ancestry(route_manager: RouteManager) -> Iterator[Path]:
    """Yield once each layout composition wraps a scanned page in, a root ending it.

    That covers layouts of folders without a page, `DIRS` roots and any above the tree.
    """
    seen: set[Path] = set()
    for page_path in _scanned_pages(route_manager):
        for layout_file in layout_chain(page_path):
            if first_visit(layout_file, seen):
                yield layout_file


@register(Tags.templates, NEXT)
def check_layout_templates(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Check every `layout.djx` for its placeholder, root marker and document shell."""
    route_manager, _init_errors = get_route_manager()
    if route_manager is None:
        return []

    messages: list[CheckMessage] = []
    for layout_file in iter_layout_ancestry(route_manager):
        messages.extend(_check_layout_file(layout_file))
    return messages


def _stray_markers(route_manager: RouteManager) -> Iterator[CheckMessage]:
    """Yield a report for each page and component template that holds a marker."""
    seen: set[Path] = set()
    for page_path in _scanned_pages(route_manager):
        template = page_path.parent / "template.djx"
        if template.exists() and first_visit(template, seen):
            yield from _stray_marker_report(template, "Page template")
    for backend in get_components_manager().backends:
        for info in backend.iter_components():
            source = info.template_path
            if source is not None and source.exists() and first_visit(source, seen):
                yield from _stray_marker_report(source, "Component template")


def _stray_marker_report(source: Path, kind: str) -> Iterator[CheckMessage]:
    """Yield the `next.pages.W022` report when `source` holds a root marker anywhere."""
    content = template_source(source)
    if content is not None and scan_root(content).markers:
        yield _stray_marker_warning(source, kind)


@register(Tags.templates, NEXT)
def check_root_marker_outside_layouts(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn about a root marker in a `template.djx` or component template."""
    route_manager, _init_errors = get_route_manager()
    if route_manager is None:
        return []
    return list(_stray_markers(route_manager))


__all__ = [
    "check_layout_templates",
    "check_root_marker_outside_layouts",
    "iter_layout_ancestry",
]
