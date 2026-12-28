"""System checks for intercepting routes, the pages that serve a zone over a target.

The router drops an intercept it cannot serve without a word, so these name each one.
"""

from __future__ import annotations

from collections.abc import Mapping
from itertools import takewhile
from typing import TYPE_CHECKING, Final, NamedTuple

from next.checks import NEXT, register
from next.checks.common import RunMemo
from next.checks.urlconfs import in_urlconf
from next.discovery import get_route_manager, iter_scanned_pages
from next.grammar import (
    ROUTE_BRACKET_PATTERN,
    captured_names,
    parse_intercept,
    strip_route_groups,
)
from next.introspect import describe_callable
from next.pages.access import routed
from next.pages.codes import (
    E_INTERCEPT_CLIMBS_ABOVE_ROOT,
    E_INTERCEPT_DEFINES_RENDER,
    E_INTERCEPT_KWARG_MISSING,
    E_INTERCEPT_NESTED,
    E_INTERCEPT_OUTSIDE_PROTOCOL,
    E_INTERCEPT_TARGET_UNROUTED,
    W_INTERCEPT_INERT_DECLARATION,
    W_INTERCEPT_LAYOUT_INERT,
)
from next.pages.errors import PageMetadataShapeError
from next.pages.gating import lost_kwargs
from next.pages.loaders import load_page_module, serves
from next.pages.manager import page
from next.pages.metadata.normalize import normalize_metadata
from next.pages.protocol import page_protocol
from next.ports import route_access_slot
from next.utils import LAYOUT_TEMPLATE

from .metadata.crumbs import declares_crumb
from .walk import tree_walk


if TYPE_CHECKING:
    import types
    from collections.abc import Iterable, Iterator
    from pathlib import Path

    from django.core.checks import CheckMessage

    from next.urls import RouteManager
    from next.urls.routes import PageRoute

    from .walk import TreeIntercept


_MARKER_HINT: Final = (
    "Point the marker at a directory that serves a page, (.) beside the intercept, "
    "one (..) per level up, or (...) from the tree root."
)


class ServedIntercept(NamedTuple):
    """One intercept page whose target its own tree routes, with its module if any.

    A lone `template.djx` is a virtual page with no module.
    """

    hit: TreeIntercept
    target: Path
    module: types.ModuleType | None


def _read_routed_trails(route_manager: RouteManager) -> dict[Path, dict[str, Path]]:
    """Return the routed pages of every tree by trail, keyed by the resolved tree."""
    trails: dict[Path, dict[str, Path]] = {}
    for router in route_manager.backends:
        for root, url_path, page_path in iter_scanned_pages(router):
            if routed(page_path):
                trails.setdefault(root.path.resolve(), {}).setdefault(
                    url_path, page_path
                )
    return trails


_routed_trails: RunMemo[dict[Path, dict[str, Path]]] = RunMemo()


def routed_trails() -> Mapping[Path, Mapping[str, Path]]:
    """Return the routed pages of every tree by trail, read once per run."""
    route_manager, _errors = get_route_manager()
    if route_manager is None:
        return {}
    return _routed_trails.get(route_manager, lambda: _read_routed_trails(route_manager))


def target_of(hit: TreeIntercept) -> Path | None:
    """Return the page of its own tree an intercept serves over, `None` for none."""
    return routed_trails().get(hit.root.path.resolve(), {}).get(hit.target_trail)


def _read_targeted() -> tuple[ServedIntercept, ...]:
    """Return every intercept page that loads and whose target its tree routes."""
    found: list[ServedIntercept] = []
    for hit in tree_walk().intercepts:
        target = target_of(hit)
        if target is None:
            continue
        module, error = load_page_module(hit.file)
        if error is None:
            found.append(ServedIntercept(hit, target, module))
    return tuple(found)


_targeted: RunMemo[tuple[ServedIntercept, ...]] = RunMemo()


def _loaded_intercepts() -> tuple[ServedIntercept, ...]:
    """Return every intercept page over a routed target, read once per run."""
    route_manager, _errors = get_route_manager()
    if route_manager is None:
        return ()
    return _targeted.get(route_manager, _read_targeted)


def targeted_intercepts() -> Iterator[ServedIntercept]:
    """Yield every intercept page that loads and whose target may ask it for a zone.

    A broken `page.py` goes to the import check, a missing target to `next.pages.E044`
    and a target outside the protocol to `next.pages.E062`.
    """
    for served in _loaded_intercepts():
        if page_protocol(served.target):
            yield served


def intercept_targets() -> Mapping[Path, Path]:
    """Return the page whose view answers for each intercept page, its target."""
    return {served.hit.file: served.target for served in _loaded_intercepts()}


def served_intercepts() -> Iterator[ServedIntercept]:
    """Yield the targeted intercept pages with a body, the only ones a zone selects.

    A body-less `page.py` only passes declarations down to the intercepts below it.
    """
    for served in targeted_intercepts():
        if serves(served.hit.file, served.module, None):
            yield served


def joined(names: Iterable[str]) -> str:
    """Return names quoted and joined in name order."""
    return ", ".join(repr(name) for name in sorted(names))


def _parameter(segment: str) -> str | None:
    """Return the URL kwarg a bracket segment captures, `None` for a literal one."""
    if ROUTE_BRACKET_PATTERN.fullmatch(segment) is None:
        return None
    return captured_names(segment)[0]


def _section_trail(raw_trail: str) -> str:
    """Return the trail of the section over the marked directory of an intercept."""
    segments = strip_route_groups(raw_trail).split("/")
    return "/".join(takewhile(lambda name: parse_intercept(name) is None, segments))


def _spelled_apart(trail: str, other: str) -> bool:
    """Whether two trails differ only in how equally named parameters are spelled."""
    left, right = trail.split("/"), other.split("/")
    if len(left) != len(right) or trail == other:
        return False
    return all(
        mine == theirs
        or ((name := _parameter(mine)) is not None and name == _parameter(theirs))
        for mine, theirs in zip(left, right, strict=True)
    )


def _target_hint(hit: TreeIntercept) -> str:
    """Return why the trail of an intercept matches no page, and how to point it."""
    trails = routed_trails()
    own = hit.root.path.resolve()
    near = sorted(
        candidate
        for candidate in trails.get(own, {})
        if _spelled_apart(hit.target_trail, candidate)
    )
    if near:
        return (
            f"The tree routes {near[0]!r}, which spells the same parameters "
            "differently. Spell the bracket directories of the intercept as the "
            "target does."
        )
    other = sorted(
        str(tree)
        for tree, held in trails.items()
        if tree != own and hit.target_trail in held
    )
    if other:
        return (
            f"The page tree {other[0]} routes it, but an intercept serves only over "
            "a page of its own tree. Move the intercept into that tree."
        )
    return _MARKER_HINT


@register(NEXT)
def check_intercept_targets(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag an intercept whose target its own tree does not route (`next.pages.E044`).

    A body-less `page.py` only passes declarations down, so it targets nothing.
    """
    return [
        E_INTERCEPT_TARGET_UNROUTED.emit(
            f"The intercept page {hit.file} targets the trail {hit.target_trail!r}, "
            f"which no page of its tree {hit.root.path} serves, so the router drops "
            "it and it never serves a zone.",
            hint=_target_hint(hit),
            obj=str(hit.file),
        )
        for hit in tree_walk().intercepts
        if target_of(hit) is None and serves(hit.file, *load_page_module(hit.file))
    ]


@register(NEXT)
def check_intercept_scope(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag a `(..)` intercept that climbs above its tree root (`next.pages.E045`)."""
    errors: list[CheckMessage] = []
    for directory in tree_walk().directories:
        name = directory.path.name
        if directory.within is not None or directory.url_trail is not None:
            continue
        if parse_intercept(name) is None:
            continue
        scope = directory.scope_trail
        errors.append(
            E_INTERCEPT_CLIMBS_ABOVE_ROOT.emit(
                f"The intercept {directory.path} climbs above its tree root, since "
                f"its (..) markers count more levels than the URL trail {scope!r} "
                "of its parent holds, so the router drops it.",
                hint=(
                    "Use one (..) per level up to the target, or (...) to target "
                    "from the tree root."
                ),
                obj=str(directory.path),
            )
        )
    return errors


@register(NEXT)
def check_nested_intercepts(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag an intercept directory inside another intercept (`next.pages.E046`)."""
    return [
        E_INTERCEPT_NESTED.emit(
            f"The intercept {directory.path} sits inside the intercept "
            f"{directory.within.source}, and the router reads no intercept nested "
            "in another, so it never serves a zone.",
            hint="Move it out beside the outer intercept, over the page it targets.",
            obj=str(directory.path),
        )
        for directory in tree_walk().directories
        if directory.within is not None
        and parse_intercept(directory.path.name) is not None
    ]


@register(NEXT)
def check_intercept_render(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag an intercept page that defines `render()` (`next.pages.E047`).

    An intercept answers zone requests alone, which render its template and skip it.
    """
    return [
        E_INTERCEPT_DEFINES_RENDER.emit(
            f"The intercept page {served.hit.file} defines render(), which never "
            "runs, since an intercept serves zone requests only and renders the "
            "zone from its template.",
            hint=(
                "Move the work into @page.context callables, or into the render() "
                "of the target page."
            ),
            obj=str(served.hit.file),
        )
        for served in served_intercepts()
        if callable(getattr(served.module, "render", None))
    ]


def _address(route: PageRoute) -> str:
    """Return the words placing a finding at one address of a page."""
    return f" at {route.url}{in_urlconf(route.urlconf)}"


def _kwarg_errors(served: ServedIntercept) -> list[CheckMessage]:
    """Return an error per set of URL kwargs an intercept sits under and a target lacks.

    An include may pass one, so each address is judged and named where they differ.
    """
    hit = served.hit
    access = route_access_slot.get()
    targets = access.page_routes(hit.root, hit.target_trail)
    section = access.page_routes(hit.root, _section_trail(hit.raw_trail))
    lacking: dict[frozenset[str], PageRoute] = {}
    for target, under in zip(targets, section, strict=False):
        lacking.setdefault(under.kwargs - target.kwargs, target)
    return [
        E_INTERCEPT_KWARG_MISSING.emit(
            f"The intercept page {hit.file} sits under the bracket directories "
            f"{joined(missing)}, which its target trail {hit.target_trail!r} "
            f"does not capture{_address(target) if len(lacking) > 1 else ''}, so a "
            "zone request passes no such kwarg to its context or its access.",
            hint=(
                "Target a page whose URL captures them, or move the intercept "
                "out from under those directories."
            ),
            obj=str(hit.file),
        )
        for missing, target in lacking.items()
        if missing
    ]


def _section_errors(served: ServedIntercept) -> list[CheckMessage]:
    """Return an error per check of the section reading a kwarg the target names too.

    The two URLs capture the name in different places, so the value is another one.
    """
    hit = served.hit
    named = captured_names(hit.target_trail)
    lost = lost_kwargs(page.contexts.graph(hit.file), hit.file)
    return [
        E_INTERCEPT_KWARG_MISSING.emit(
            f"{describe_callable(func)} is a check the section of the intercept page "
            f"{hit.file} passes down, and it reads the URL kwarg {name!r}. The target "
            f"trail {hit.target_trail!r} captures another segment under that name, so "
            "a zone request gives the check no value and answers 500.",
            hint=(
                "Rename the bracket directory of the section, drop "
                "inherit_context=True from the check, or move the intercept out from "
                "under the segment."
            ),
            obj=str(hit.file),
        )
        for name, func in lost.items()
        if name in named
    ]


@register(NEXT)
def check_intercept_url_kwargs(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag an intercept URL kwarg its target lacks (`next.pages.E048`).

    A zone request carries only the target kwargs, so `next.deps.E007` judges `obj=`.
    """
    errors: list[CheckMessage] = []
    for served in served_intercepts():
        errors.extend(_kwarg_errors(served))
        errors.extend(_section_errors(served))
    return errors


def _inert_declarations(served: ServedIntercept) -> list[str]:
    """Return what an intercept page declares that its zone response never carries."""
    found: list[str] = []
    raw, _entry = page.metadata_declaration(served.hit.file)
    if isinstance(raw, Mapping):
        try:
            segment = normalize_metadata(raw, source=str(served.hit.file))
        except PageMetadataShapeError:
            segment = None
        if declares_crumb(segment):
            found.append("a breadcrumb")
    found.extend(
        name
        for name in ("headers", "cache", "frame_ancestors")
        if getattr(served.module, name, None) is not None
    )
    return found


@register(NEXT)
def check_intercept_inert_declarations(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn about what an intercept page declares in vain (`next.pages.W032`).

    A zone response keeps the headers of its target, is never cached, gives no crumb.
    """
    warnings: list[CheckMessage] = []
    for served in served_intercepts():
        inert = _inert_declarations(served)
        if not inert:
            continue
        listed = ", ".join(inert[:-1])
        named = f"{listed} and {inert[-1]}" if listed else inert[0]
        warnings.append(
            W_INTERCEPT_INERT_DECLARATION.emit(
                f"The intercept page {served.hit.file} declares {named}, which "
                "never take effect. Its zone response carries the headers of its "
                "target, is never cached and builds no breadcrumbs.",
                hint="Drop them from the intercept, or declare them on the target.",
                obj=str(served.hit.file),
            )
        )
    return warnings


def _outside_error(served: ServedIntercept) -> CheckMessage | None:
    """Return `next.pages.E062` for an intercept or a target outside the protocol."""
    file, target = served.hit.file, served.target
    if not page_protocol(target):
        problem = (
            f"over {target}, which is outside the protocol and answers a zone request "
            "with its own document, so the intercept never opens"
        )
        page_path = target
    elif not page_protocol(file):
        problem = (
            f"over {target} from outside the protocol, yet the target is in it and "
            "answers its zone requests, so the declaration hides nothing"
        )
        page_path = file
    else:
        return None
    return E_INTERCEPT_OUTSIDE_PROTOCOL.emit(
        f"The intercept page {file} serves {problem}.",
        hint=f"Call page.protocol(enabled=True) in {page_path}, or remove the "
        "intercept.",
        obj=str(file),
    )


@register(NEXT)
def check_intercept_protocol(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag an intercept or a target outside the protocol (`next.pages.E062`)."""
    return [
        error
        for served in _loaded_intercepts()
        if serves(served.hit.file, served.module, None)
        and (error := _outside_error(served)) is not None
    ]


@register(NEXT)
def check_intercept_layouts(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about a `layout.djx` inside an intercept directory (`next.pages.W026`)."""
    warnings: list[CheckMessage] = []
    seen: set[Path] = set()
    for directory in tree_walk().directories:
        scope = directory.scope
        if scope is None or directory.url_trail is None:
            continue
        layout = directory.path / LAYOUT_TEMPLATE
        if layout in seen or not layout.is_file():
            continue
        seen.add(layout)
        warnings.append(
            W_INTERCEPT_LAYOUT_INERT.emit(
                f"{layout} sits inside the intercept {scope.source}, and no layout "
                "wraps a zone response, so its markup never renders.",
                hint=(
                    "Move the markup into the intercept template, or into a layout "
                    "above the intercept."
                ),
                obj=str(layout),
            )
        )
    return warnings


__all__ = [
    "ServedIntercept",
    "check_intercept_inert_declarations",
    "check_intercept_layouts",
    "check_intercept_protocol",
    "check_intercept_render",
    "check_intercept_scope",
    "check_intercept_targets",
    "check_intercept_url_kwargs",
    "check_nested_intercepts",
    "intercept_targets",
    "joined",
    "routed_trails",
    "served_intercepts",
    "target_of",
    "targeted_intercepts",
]
