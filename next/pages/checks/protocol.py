"""System check for `page.protocol()` and the pages it takes out, which others read."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from next.checks import NEXT, register
from next.checks.common import DeclaringCall, RunMemo, misplaced_errors
from next.discovery import get_route_manager
from next.pages.access import routed
from next.pages.codes import E_PAGE_PROTOCOL_OUTSIDE_PAGE
from next.pages.loaders import PAGE_MODULE, renders_itself
from next.pages.protocol import page_protocol, protocol_declaration

from .access import load_declarations, tree_pages
from .composed import iter_composed_pages
from .intercepts import intercept_targets
from .walk import tree_walk


if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from django.core.checks import CheckMessage
    from django.template.base import Template


_PROTOCOL_CALL: Final = DeclaringCall(
    "page.protocol()", E_PAGE_PROTOCOL_OUTSIDE_PAGE, PAGE_MODULE, "page"
)

BACK_HINT: Final = "bring the page back with page.protocol(enabled=True)."
"""The close of every hint about a page outside the protocol."""


@register(NEXT)
def check_protocol_declarations(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report a `page.protocol()` call outside a `page.py` (`next.pages.E061`)."""
    load_declarations()
    return misplaced_errors(_PROTOCOL_CALL, protocol_declaration.outside())


def _read_bare() -> tuple[Path, ...]:
    """Return each routed page outside the protocol, every intercept left out."""
    intercepts = {hit.file for hit in tree_walk().intercepts}
    return tuple(
        page_path
        for page_path, _access in tree_pages()
        if not page_protocol(page_path)
        and page_path not in intercepts
        and routed(page_path)
    )


_bare: RunMemo[tuple[Path, ...]] = RunMemo()


def bare_pages() -> tuple[Path, ...]:
    """Return each page whose own view answers outside the protocol, read once per run.

    An intercept has no view of its own, so `next.pages.E062` judges it instead.
    """
    route_manager, _errors = get_route_manager()
    return _bare.get(route_manager, _read_bare)


def bare_templates() -> Iterator[tuple[Path, Template]]:
    """Yield each page outside the protocol with the template its requests render.

    A page with a `render()` is left out, as it may answer without a layout.
    """
    bare = set(bare_pages())
    for page_path, template in iter_composed_pages():
        if page_path in bare and not renders_itself(page_path):
            yield page_path, template


def protocol_templates() -> Iterator[tuple[Path, Template]]:
    """Yield each composed page a partial request may render, with its template.

    The view of its target answers for an intercept, whatever the intercept declares.
    """
    targets = intercept_targets()
    for page_path, template in iter_composed_pages():
        if page_protocol(targets.get(page_path, page_path)):
            yield page_path, template


__all__ = [
    "BACK_HINT",
    "bare_pages",
    "bare_templates",
    "check_protocol_declarations",
    "protocol_templates",
]
