"""System check for the forms and actions of a page outside the protocol."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from django.core.checks import CheckMessage, Tags

from next.checks import NEXT, register
from next.forms.codes import E_FORMS_PAGE_OUTSIDE_PROTOCOL
from next.forms.nodes import FormNode
from next.pages.checks.protocol import bare_pages, bare_templates
from next.pages.loaders import PAGE_MODULE

from .sources import iter_registered_actions


if TYPE_CHECKING:
    from collections.abc import Iterator


def _page_actions() -> dict[Path, list[str]]:
    """Return the page-scoped actions of each `page.py` their directory answers to."""
    owned: dict[Path, list[str]] = {}
    for meta in iter_registered_actions():
        if meta.scope == "page":
            page_path = Path(meta.file_path).parent / PAGE_MODULE
            owned.setdefault(page_path, []).append(meta.name)
    return owned


def _unanswered() -> Iterator[tuple[Path, str]]:
    """Yield each page outside the protocol whose POST has no origin, and what posts."""
    pages = bare_pages()
    if not pages:
        return
    owned = _page_actions()
    posting = {
        page_path
        for page_path, template in bare_templates()
        if template.nodelist.get_nodes_by_type(FormNode)
    }
    for page_path in pages:
        found: list[str] = []
        if names := owned.get(page_path):
            found.append(f"owns the actions {', '.join(map(repr, sorted(names)))}")
        if page_path in posting:
            found.append("renders a {% form %} in its composed template")
        if found:
            yield page_path, " and ".join(found)


@register(Tags.templates, NEXT)
def check_forms_outside_protocol(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Error on an action or a form of a page outside the protocol (`next.forms.E032`).

    Dispatch takes the address of such a page for no origin, as it does a missing one.
    """
    return [
        E_FORMS_PAGE_OUTSIDE_PROTOCOL.emit(
            f"{page_path} is outside the protocol and {found}. Dispatch takes the "
            "address of the page for no origin, so every POST from it answers 400 and "
            "no action runs.",
            hint="Move the form and its action to a page in the protocol. For a form "
            "of a layout, cut the layout away with a layout.djx marked "
            "{% layout root %} beside the page, or bring the page back with "
            "page.protocol(enabled=True).",
            obj=str(page_path),
        )
        for page_path, found in _unanswered()
    ]


__all__ = ["check_forms_outside_protocol"]
