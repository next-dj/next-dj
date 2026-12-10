"""System checks for the shape of a routed pages tree on disk."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from django.conf import settings
from django.urls.converters import get_converters

from next.checks import NEXT, register
from next.checks.common import WALK_HINT
from next.conf import next_framework_settings
from next.discovery import (
    PageRootsError,
    first_visit,
    get_page_roots,
    get_route_manager,
    page_tree_skip_names,
    read_page_roots,
)
from next.grammar import normalise_route_name
from next.pages.access import routed
from next.pages.codes import (
    E_PAGE_ARGS_SYNTAX_INCOMPLETE,
    E_PAGE_ARGS_SYNTAX_INVALID,
    E_PAGE_PARAMETER_DIRECTORY_SERVES_NOTHING,
    E_PAGE_PARAMETER_SYNTAX_INVALID,
    E_PAGE_ROOTS_INVALID,
    E_PAGE_STRUCTURE_WALK_FAILED,
    W_PAGE_TREE_UNROUTED,
)
from next.utils import list_page_dir, routes_into, walk_page_tree


if TYPE_CHECKING:
    from collections.abc import Iterator

    from django.core.checks import CheckMessage


logger = logging.getLogger(__name__)

_PARAMETER_FORMAT_HINT = "Use [param] or [type:param] format."
_ARGS_FORMAT_HINT = "Use [[args]] format."


@register(NEXT)
def check_pages_structure(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Check each router's pages tree for layouts, naming, and structure."""
    errors: list[CheckMessage] = []

    route_manager, _init_errors = get_route_manager()
    if route_manager is None:
        return []

    # Nested and doubly-mounted roots reach one directory through several trees.
    seen: set[Path] = set()
    for router in route_manager.backends:
        # The one check naming a failing `page_roots`, so one report per router.
        try:
            roots = read_page_roots(router)
        except PageRootsError as e:
            # Only a raised failure has a traceback, a wrong shape has none.
            hint = None
            if e.__cause__ is not None:
                logger.exception("a router failed to report its page trees")
                detail = f"{e}: {e.__cause__}"
            else:
                detail = str(e)
                hint = (
                    "page_roots() returns a list of next.urls.PageRoot entries, "
                    "each pairing a directory with its label."
                )
            errors.append(E_PAGE_ROOTS_INVALID.emit(detail, hint=hint, obj=settings))
            continue
        skip_dir_names = page_tree_skip_names(router)
        try:
            for root in roots:
                errors.extend(
                    _check_pages_directory(root.path, root.label, seen, skip_dir_names)
                )
        except (AttributeError, OSError) as e:
            errors.append(
                E_PAGE_STRUCTURE_WALK_FAILED.emit(
                    f"{type(router).__name__} page trees could not be walked to "
                    f"check their structure: {e}",
                    hint=WALK_HINT,
                    obj=settings,
                )
            )

    return errors


def _configured_pages_dir_names() -> list[str]:
    """Return the `PAGES_DIR` name every `PAGE_BACKENDS` entry declares."""
    return [
        name
        for entry in next_framework_settings.PAGE_BACKENDS
        if isinstance(entry, dict) and isinstance(name := entry.get("PAGES_DIR"), str)
        if name
    ]


def _working_directory_page_trees() -> list[Path]:
    """Return each distinct `PAGES_DIR` directory sitting beside the process."""
    cwd = Path.cwd()
    trees: dict[Path, None] = {}
    for name in _configured_pages_dir_names():
        candidate = (cwd / name).resolve()
        if candidate.is_dir():
            trees[candidate] = None
    return list(trees)


def _touches_a_routed_tree(directory: Path, routed: set[Path]) -> bool:
    """Whether a routed page tree is this directory, or sits above or below it.

    A tree nested inside makes the directory part of a served layout.
    """
    return any(
        root.is_relative_to(directory) or directory.is_relative_to(root)
        for root in routed
    )


def _holds_a_page(directory: Path) -> bool:
    """Whether the walk finds anything under `directory` the router would route.

    The walk refuses no directory name, because an unrouted tree has no skip set.
    """
    return next(walk_page_tree(directory), None) is not None


@register(NEXT)
def check_unrouted_working_directory_pages(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn when a pages tree beside the process goes unrouted (`next.pages.W002`).

    Nothing else reports this, since the other checks only walk trees routers report.
    """
    route_manager, _init_errors = get_route_manager()
    if route_manager is None:
        return []
    routed = {
        root.path.resolve()
        for router in route_manager.backends
        for root in get_page_roots(router)
    }
    return [
        W_PAGE_TREE_UNROUTED.emit(
            f"{directory} holds pages that no configured router routes, so "
            "nothing under it is served. Name the directory in "
            "NEXT_FRAMEWORK['PAGE_BACKENDS'] DIRS, or set that entry's "
            "APP_DIRS to False, which routes BASE_DIR / PAGES_DIR when DIRS "
            "names no root.",
            obj=str(directory),
        )
        for directory in _working_directory_page_trees()
        if not _touches_a_routed_tree(directory, routed) and _holds_a_page(directory)
    ]


def _is_bracket_segment(name: str) -> bool:
    """Whether a directory name is bracketed, the shape of a routed parameter."""
    return name.startswith("[") and name.endswith("]")


def _is_args_segment(name: str) -> bool:
    """Whether a directory name is the doubly bracketed wildcard segment."""
    return name.startswith("[[") and name.endswith("]]")


def _check_directory_syntax(
    directories: list[Path], pages_path: Path, context: str
) -> list[CheckMessage]:
    """Check directory names under `pages_path` for valid bracket syntax."""
    errors: list[CheckMessage] = []

    for item in directories:
        dir_name_str = item.name
        relative_path = item.relative_to(pages_path)

        # The wildcard form is read first, because `[[args]]` also opens with `[`.
        if _is_args_segment(dir_name_str):
            reason = _args_syntax_error(dir_name_str)
            if reason is not None:
                errors.append(
                    E_PAGE_ARGS_SYNTAX_INVALID.emit(
                        f"{context} pages: Invalid args syntax "
                        f'"{dir_name_str}" in {relative_path}. {reason}',
                        obj=settings,
                    )
                )

        elif _is_bracket_segment(dir_name_str):
            reason = _parameter_syntax_error(dir_name_str)
            if reason is not None:
                errors.append(
                    E_PAGE_PARAMETER_SYNTAX_INVALID.emit(
                        f"{context} pages: Invalid parameter syntax "
                        f'"{dir_name_str}" in {relative_path}. {reason}',
                        obj=settings,
                    )
                )

        elif dir_name_str.startswith("["):
            errors.append(
                E_PAGE_ARGS_SYNTAX_INCOMPLETE.emit(
                    f"{context} pages: Incomplete args syntax "
                    f'"{dir_name_str}" in {relative_path}. '
                    f"Use [[args]] format.",
                    obj=settings,
                )
            )

    return errors


def _check_missing_page_files(
    directories: list[Path],
    pages_path: Path,
    context: str,
    skip_dir_names: frozenset[str],
) -> list[CheckMessage]:
    """Check that every routed parameter directory serves a page at some depth.

    Only what the router routes counts, never a `layout.djx` or a bodyless `page.py`.
    """
    errors: list[CheckMessage] = []

    for item in directories:
        if not _is_bracket_segment(item.name):
            continue
        relative = item.relative_to(pages_path)
        if any(routed(page) for _trail, page in walk_page_tree(item, skip_dir_names)):
            continue
        errors.append(
            E_PAGE_PARAMETER_DIRECTORY_SERVES_NOTHING.emit(
                f"{context} pages: Parameter directory "
                f'"{relative}" serves no page. Add a page.py with a body or a '
                "template.djx in it or below it.",
                obj=settings,
            )
        )

    return errors


def _iter_routed_directories(
    pages_path: Path, skip_dir_names: frozenset[str]
) -> Iterator[Path]:
    """Yield every directory under `pages_path` the router's own walk enters.

    A refused name takes its subtree with it, so only routable directories are named.
    """
    for item in list_page_dir(pages_path).children:
        if routes_into(item.name, skip_dir_names):
            yield item
            yield from _iter_routed_directories(item, skip_dir_names)


def _check_pages_directory(
    pages_path: Path, context: str, seen: set[Path], skip_dir_names: frozenset[str]
) -> list[CheckMessage]:
    """Check a specific pages directory for issues, skipping directories in `seen`."""
    if not pages_path.exists():
        return []

    directories = [
        item
        for item in _iter_routed_directories(pages_path, skip_dir_names)
        if first_visit(item, seen)
    ]
    errors = _check_directory_syntax(directories, pages_path, context)
    errors.extend(
        _check_missing_page_files(directories, pages_path, context, skip_dir_names)
    )
    return errors


def _route_name_error(name: str) -> str | None:
    """Return why Django refuses `name` between its angle brackets, or `None`.

    Django compiles a route when the pattern is built, so a refusal is a traceback.
    """
    if normalise_route_name(name).isidentifier():
        return None
    return (
        f"Parameter name {name!r} is no valid Python identifier once '-' is "
        "read as '_', and Django refuses such a name when it compiles the route."
    )


def _converter_error(converter: str) -> str | None:
    """Return why Django knows no such converter, or `None` when it knows one.

    The registry is read per check, so a converter a project registers counts too.
    """
    registered = get_converters()
    if converter in registered:
        return None
    known = ", ".join(sorted(registered))
    return (
        f"No Django URL converter is registered under the name {converter!r}. "
        f"Registered converters: {known}."
    )


def _parameter_syntax_error(param_str: str) -> str | None:
    """Return why a `[param]` directory names no route, or `None` when it does."""
    content = param_str[1:-1]
    if ":" not in content:
        name = content.strip()
        return _PARAMETER_FORMAT_HINT if not name else _route_name_error(name)
    type_name, param_name = content.split(":", 1)
    if ":" in param_name:
        return _PARAMETER_FORMAT_HINT
    converter = type_name.strip()
    name = param_name.strip()
    if not converter or not name:
        return _PARAMETER_FORMAT_HINT
    return _converter_error(converter) or _route_name_error(name)


def _args_syntax_error(args_str: str) -> str | None:
    """Return why a `[[args]]` directory names no route, or `None` when it does.

    The name is read unstripped, since Django allows no whitespace in a route parameter.
    """
    content = args_str[2:-2]
    if not content.strip():
        return _ARGS_FORMAT_HINT
    return _route_name_error(content)


__all__ = ["check_pages_structure", "check_unrouted_working_directory_pages"]
