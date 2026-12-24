"""System checks for the access a `page.py` declares.

Every page of every tree is read once per run, which loads each `page.py` over it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from next.checks import NEXT, register
from next.checks.common import RunMemo
from next.components.sources import import_component_modules
from next.discovery import (
    discover_page_registrations,
    first_visit,
    get_route_manager,
    iter_scanned_page_pairs,
)
from next.pages.access import page_access
from next.pages.codes import (
    E_PAGE_ACCESS_DECLARATION_UNBOUND,
    E_PAGE_PUBLIC_BESIDE_REQUIREMENT,
    E_PAGE_RENDER_REFUSES_UNGUARDED,
)
from next.pages.guards import scans_as_refusal
from next.pages.loaders import PAGE_MODULE, in_page_tree, layout_chain, load_page_module
from next.pages.manager import page
from next.pages.protocol import page_protocol
from next.pages.skeletons import PAGE_BODY, declared_zones
from next.permissions.access import declarations, declared, declared_files
from next.permissions.manager import permission_manager
from next.permissions.markers import OPEN
from next.ports import action_owners_slot


if TYPE_CHECKING:
    from pathlib import Path

    from django.core.checks import CheckMessage

    from next.pages.access import PageAccess


class TreePage(NamedTuple):
    """One page of a routed tree with the access its chain gives it."""

    page_path: Path
    access: PageAccess


def _read_trees() -> tuple[TreePage, ...]:
    """Load every `page.py` of the routed trees and read the rule of each."""
    route_manager, _errors = get_route_manager()
    if route_manager is None:
        return ()
    discover_page_registrations(route_manager)
    seen: set[Path] = set()
    return tuple(
        TreePage(page_path, page_access(page_path))
        for router in route_manager.backends
        for _url_path, page_path in iter_scanned_page_pairs(router)
        if first_visit(page_path, seen)
    )


_trees: RunMemo[tuple[TreePage, ...]] = RunMemo()


def tree_pages() -> tuple[TreePage, ...]:
    """Return every `page.py` of the routed trees with its rule, read once per run."""
    route_manager, _errors = get_route_manager()
    return _trees.get(route_manager, _read_trees)


def load_declarations() -> None:
    """Run every `page.py` and `component.py`, so each declaration is in."""
    tree_pages()
    import_component_modules()


def access_in_use() -> bool:
    """Return whether the project declares access, by a declaration or a permission.

    The access checks of a page and its actions stay silent for a project without one.
    """
    load_declarations()
    return bool(declared_files() or permission_manager.registry)


@register(NEXT)
def check_public_beside_requirements(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Flag a `public()` beside a requirement of the same `page.py` (`next.pages.E040`).

    The requirement still binds the page, so the `public()` opens nothing.
    """
    return [
        E_PAGE_PUBLIC_BESIDE_REQUIREMENT.emit(
            f"public() in {file_path} sits beside its own login_required() or "
            "permission_required(), with or without inherit=True. The requirement "
            "still binds, so the public() opens nothing.",
            hint=(
                "Keep public() or the requirements, not both. To open one page "
                "under a guarded directory, declare page.public() in that page alone."
            ),
            obj=str(file_path),
        )
        for file_path in sorted(entry.page_path for entry in tree_pages())
        if (rule := declared(file_path)).public and rule.requirements
    ]


def passes_down(file_path: Path) -> bool:
    """Return whether a `page.py` passes access or context to the pages below it."""
    if declarations.inherited(file_path) is not OPEN:
        return True
    return page.contexts.passes_context(file_path)


def declares_for_itself(file_path: Path) -> bool:
    """Return whether a `page.py` declares access only a page of its own would take.

    A `public()` beside a requirement of the same file is left to `next.pages.E040`.
    """
    own, passed = declared(file_path), declarations.inherited(file_path)
    if own.public and own.requirements:
        return False
    if own.public and not passed.public:
        return True
    return not set(own.requirements).issubset(passed.requirements)


_COMPONENT_MODULE = "component.py"


def _segment_module(file_path: Path) -> bool:
    """Return whether an endpoint reads the declarations of `file_path`."""
    if file_path.name == _COMPONENT_MODULE:
        return True
    return file_path.name == PAGE_MODULE and in_page_tree(file_path.parent)


@register(NEXT)
def check_declaring_modules(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag an access declaration bound to a file no endpoint reads (`next.pages.E041`).

    A loader may run a `page.py` outside every tree, whose declarations guard nothing.
    """
    tree_pages()
    return [
        E_PAGE_ACCESS_DECLARATION_UNBOUND.emit(
            f"An access declaration binds to {file_path}, which is no page.py of "
            "a page tree and no component.py, so it guards nothing.",
            hint=(
                "Move the module into a page tree, or drop its access declarations. "
                "A declaration from a helper module raises when the page loads."
            ),
            obj=str(file_path),
        )
        for file_path in declared_files()
        if not _segment_module(file_path)
    ]


def _hosts_zone(page_path: Path) -> bool:
    """Return whether a zone of a page or a layout over it may be asked for."""
    if not page_protocol(page_path):
        return False
    directory = page_path.parent
    sources = (directory / PAGE_BODY, page_path, *layout_chain(page_path))
    return any(declared_zones(source) for source in sources)


def _declares_guard(page_path: Path) -> bool:
    """Return whether the context of a page runs a callable declared `guard=True`."""
    return any(step.guard for step in page.contexts.graph(page_path).steps)


def _refusing_renders() -> list[tuple[Path, str]]:
    """Return each page whose `render()` refuses, with what a refusal skips.

    Neither a rule nor a row refuses a visitor the `render()` does, a guard step does.
    """
    owners = action_owners_slot.get().page_files()
    found: list[tuple[Path, str]] = []
    for page_path, access in tree_pages():
        if access.broken is not None:
            continue
        module, _error = load_page_module(page_path)
        render = getattr(module, "render", None)
        if not callable(render) or not scans_as_refusal(render):
            continue
        hosted = [
            name
            for name, hosts in (
                ("a form action", page_path in owners),
                ("a zone", _hosts_zone(page_path)),
            )
            if hosts
        ]
        if hosted and not _declares_guard(page_path):
            found.append((page_path, " and ".join(hosted)))
    return found


@register(NEXT)
def check_render_refusals(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag a `render()` that refuses on a page with no guard step (`next.pages.E060`).

    Only the view of the page runs its `render()`, so no other entry meets the refusal.
    """
    return [
        E_PAGE_RENDER_REFUSES_UNGUARDED.emit(
            f"render() in {page_path} refuses a visitor with a redirect, a status "
            "of 300 or above, or a 404, 403 or 400 it raises, and the page hosts "
            f"{hosted} while it declares no guard step. render() runs only when the "
            "page itself is visited, so an action POST, a zone morph and a boundary "
            "reload never meet that refusal, whatever access rule the page declares "
            "and whatever DObject rows its admission loads.",
            hint=(
                "Move the check into a @context(..., guard=True) callable, which "
                "every entry runs. It raises the 404 or 403 the render() raised, or "
                "returns the response the render() returned, which then answers "
                "every entry."
            ),
            obj=str(page_path),
        )
        for page_path, hosted in sorted(_refusing_renders())
    ]


__all__ = [
    "access_in_use",
    "check_declaring_modules",
    "check_public_beside_requirements",
    "check_render_refusals",
    "declares_for_itself",
    "load_declarations",
    "passes_down",
    "tree_pages",
]
