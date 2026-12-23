"""System checks for the boundary a `page.py` or a `component.py` declares."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, cast

from django.core.checks import Tags

from next.checks import NEXT, register
from next.checks.common import DeclaringCall, misplaced_error, misplaced_errors
from next.components.defer import COMPONENT_MODULE, defer_declarations
from next.defer.codes import (
    E_BOUNDARY_OUTSIDE_MODULE,
    W_DEFER_IDLE_PAGE_DEFER,
    W_DEFER_PAGE_OUTSIDE_PROTOCOL,
)
from next.pages.checks.access import load_declarations
from next.pages.checks.protocol import bare_pages, protocol_templates
from next.pages.defer import defer_declaration, page_defer
from next.pages.loaders import PAGE_MODULE
from next.pages.nodes import PageBoundaryNode


if TYPE_CHECKING:
    from django.core.checks import CheckMessage
    from django.template import Template


_DEFER: Final = DeclaringCall(
    "page.defer()", E_BOUNDARY_OUTSIDE_MODULE, PAGE_MODULE, "page"
)


@register(NEXT)
def check_boundary_declarations(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report a page or component boundary call off its module (`next.defer.E002`)."""
    load_declarations()
    errors = misplaced_errors(_DEFER, defer_declaration.outside())
    errors.extend(
        misplaced_error(
            DeclaringCall(
                call, E_BOUNDARY_OUTSIDE_MODULE, COMPONENT_MODULE, "component"
            ),
            file_path,
        )
        for file_path, call in defer_declarations.outside()
    )
    return errors


def _defers(template: Template) -> bool:
    """Whether a `loading.djx` defers the page `template` composes."""
    nodes = cast(
        "list[PageBoundaryNode]", template.nodelist.get_nodes_by_type(PageBoundaryNode)
    )
    return any(node.loading is not None for node in nodes)


@register(Tags.templates, NEXT)
def check_idle_page_defer(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about a `page.defer()` no `loading.djx` defers (`next.defer.W016`)."""
    return [
        W_DEFER_IDLE_PAGE_DEFER.emit(
            f"page.defer() in {page_path} tunes the job of a page boundary, and no "
            "loading.djx in the directory of the page or above it defers the page, so "
            "the call changes nothing.",
            hint="Add a loading.djx to the directory of the page or a directory above "
            "it, or remove the page.defer() call.",
            obj=str(page_path),
        )
        for page_path, template in protocol_templates()
        if page_defer(page_path) is not None and not _defers(template)
    ]


@register(NEXT)
def check_defer_outside_protocol(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about `page.defer()` of a page outside the protocol (`next.defer.W018`)."""
    return [
        W_DEFER_PAGE_OUTSIDE_PROTOCOL.emit(
            f"{page_path} calls page.defer() while the page is outside the protocol, "
            "where a page boundary renders in place and queues no job, so the call "
            "changes nothing.",
            hint="Remove the page.defer() call, or bring the page back with "
            "page.protocol(enabled=True).",
            obj=str(page_path),
        )
        for page_path in bare_pages()
        if page_defer(page_path) is not None
    ]


__all__ = [
    "check_boundary_declarations",
    "check_defer_outside_protocol",
    "check_idle_page_defer",
]
