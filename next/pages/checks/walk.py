"""One walk of every routed directory of the page trees, shared by the checks of a run.

The router's walk drops a malformed or unresolved intercept, so the checks walk here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from next.checks.common import RunMemo
from next.discovery import (
    first_visit,
    get_page_roots,
    get_route_manager,
    page_tree_skip_names,
)
from next.grammar import (
    is_intercept_name,
    is_route_group,
    join_trail,
    parse_intercept,
    resolve_intercept,
)
from next.utils import (
    BYTECODE_DIR,
    PAGE_FILES,
    PageDir,
    is_within,
    read_page_dir,
    routes_into,
)


if TYPE_CHECKING:
    from pathlib import Path

    from next.urls import RouteManager
    from next.utils import PageRoot


_NOTHING: Final = PageDir(frozenset(), ())


def _is_visible(name: str) -> bool:
    return not name.startswith(".")


def _read_content(directory: Path) -> PageDir | None:
    """List what counts in `directory`, `None` when it is there but does not list."""
    try:
        files, children = read_page_dir(directory)
    except (FileNotFoundError, NotADirectoryError):
        return _NOTHING
    except OSError:
        return None
    return PageDir(
        frozenset(filter(_is_visible, files)),
        tuple(child for child in children if child.name != BYTECODE_DIR),
    )


class _TreeReader:
    """Read each directory of the page trees once a run, telling content from leftovers.

    Hidden files and bytecode are no content, so a removed page leaves nothing behind.
    """

    __slots__ = ("_contents", "_held")

    def __init__(self) -> None:
        """Start with no directory read."""
        self._contents: dict[Path, PageDir | None] = {}
        self._held: dict[Path, bool] = {}

    def _content(self, directory: Path) -> PageDir | None:
        if directory not in self._contents:
            self._contents[directory] = _read_content(directory)
        return self._contents[directory]

    def holds_files(self, directory: Path) -> bool:
        """Return whether a visible file or a link to a directory sits at any depth.

        A link is content unfollowed, so a link to a parent directory ends the search.
        """
        held = self._held.get(directory)
        if held is None:
            content = self._content(directory)
            held = (
                content is None
                or bool(content.files)
                or any(
                    child.is_symlink() or self.holds_files(child)
                    for child in content.children
                )
            )
            self._held[directory] = held
        return held

    def listing(self, directory: Path) -> PageDir:
        """List `directory` without its leftovers, a link to a leftover being a file.

        A clone lacks the leftover, so there the link points nowhere.
        """
        files, children = self._content(directory) or _NOTHING
        kept: list[Path] = []
        dangling: set[str] = set()
        for child in children:
            if self.holds_files(child):
                kept.append(child)
            elif child.is_symlink() and _is_visible(child.name):
                dangling.add(child.name)
        return PageDir(files | dangling, tuple(kept))


_readers: RunMemo[_TreeReader] = RunMemo()


def _reader() -> _TreeReader:
    route_manager, _errors = get_route_manager()
    return _readers.get(route_manager, _TreeReader)


def holds_files(directory: Path) -> bool:
    """Return whether `directory` holds a file at any depth, hidden and bytecode aside.

    A directory that does not list counts, so a permission problem is never hidden.
    """
    return _reader().holds_files(directory)


def tree_listing(directory: Path) -> PageDir:
    """List the visible files of `directory` and the subdirectories that hold files.

    The page checks read a tree through it, so a removed page leaves nothing to report.
    """
    return _reader().listing(directory)


@dataclass(frozen=True, slots=True)
class InterceptScope:
    """The intercept directory a directory lies in and the trail it targets."""

    source: Path
    target_trail: str


@dataclass(frozen=True, slots=True)
class TreeDirectory:
    """One routed directory with the URL trail of its level and its own.

    `url_trail` is `None` where the router walks no further, `within` the scope above.
    """

    path: Path
    scope_trail: str
    url_trail: str | None
    within: InterceptScope | None
    scope: InterceptScope | None
    skip_names: frozenset[str]


@dataclass(frozen=True, slots=True)
class TreeIntercept:
    """One page under an intercept directory and the trail it targets."""

    root: PageRoot
    file: Path
    raw_trail: str
    target_trail: str


@dataclass(frozen=True, slots=True)
class TreeWalk:
    """Every routed directory and every intercept page the walk of a run found."""

    directories: tuple[TreeDirectory, ...] = ()
    intercepts: tuple[TreeIntercept, ...] = ()


def _entered(
    directory: Path, url_trail: str, within: InterceptScope | None
) -> InterceptScope | None:
    """Return the scope of an intercept directory the router enters, `None` for none.

    A malformed name, a `(..)` past the root and a nested intercept are never entered.
    """
    parsed = parse_intercept(directory.name)
    if parsed is None or within is not None:
        return None
    target_trail = resolve_intercept(url_trail, *parsed)
    if target_trail is None:
        return None
    return InterceptScope(directory, target_trail)


class _Walker:
    """Collect the directories of one tree as the router walks it.

    Only a tree its own router reports inside it is left to that tree's walk.
    """

    def __init__(
        self,
        root: PageRoot,
        skip_names: frozenset[str],
        nested: frozenset[Path],
        directories: list[TreeDirectory],
        intercepts: list[TreeIntercept],
    ) -> None:
        """Start over a tree, the resolved trees inside it and the lists to fill."""
        self.root = root
        self.skip_names = skip_names
        self.nested = nested
        self.directories = directories
        self.intercepts = intercepts

    def level(
        self,
        directory: Path,
        raw_trail: str,
        url_trail: str,
        within: InterceptScope | None,
    ) -> None:
        """Record each routed child of `directory`, entering those the router enters."""
        for child in tree_listing(directory).children:
            name = child.name
            if not routes_into(name, self.skip_names):
                continue
            if self.nested and child.resolve() in self.nested:
                continue
            raw = join_trail(raw_trail, name)
            scope = within
            child_trail: str | None
            if is_intercept_name(name):
                entered = _entered(child, url_trail, within)
                child_trail = None if entered is None else entered.target_trail
                scope = within if entered is None else entered
            elif is_route_group(name):
                child_trail = url_trail
            else:
                child_trail = join_trail(url_trail, name)
            self.directories.append(
                TreeDirectory(
                    child, url_trail, child_trail, within, scope, self.skip_names
                )
            )
            if child_trail is not None:
                self.enter(child, raw, child_trail, scope)

    def enter(
        self,
        directory: Path,
        raw_trail: str,
        url_trail: str,
        scope: InterceptScope | None,
    ) -> None:
        """Record the intercept page of `directory`, then walk the level below it."""
        if scope is not None and not tree_listing(directory).files.isdisjoint(
            PAGE_FILES
        ):
            self.intercepts.append(
                TreeIntercept(self.root, directory / "page.py", raw_trail, url_trail)
            )
        self.level(directory, raw_trail, url_trail, scope)


def _walk(route_manager: RouteManager) -> TreeWalk:
    """Walk every tree each router reports, a tree two routers share walked once."""
    reached: set[Path] = set()
    directories: list[TreeDirectory] = []
    intercepts: list[TreeIntercept] = []
    for router in route_manager.backends:
        skip_names = page_tree_skip_names(router)
        roots = get_page_roots(router)
        for root in roots:
            if not first_visit(root.path, reached):
                continue
            here = root.path.resolve()
            nested = frozenset(
                other
                for other in (found.path.resolve() for found in roots)
                if other != here and is_within(other, here)
            )
            _Walker(root, skip_names, nested, directories, intercepts).level(
                root.path, "", "", None
            )
    return TreeWalk(tuple(directories), tuple(intercepts))


_walks: RunMemo[TreeWalk] = RunMemo()


def tree_walk() -> TreeWalk:
    """Return the walk of every routed tree, taken once per run."""
    route_manager, _errors = get_route_manager()
    if route_manager is None:
        return TreeWalk()
    return _walks.get(route_manager, lambda: _walk(route_manager))


__all__ = [
    "InterceptScope",
    "TreeDirectory",
    "TreeIntercept",
    "TreeWalk",
    "holds_files",
    "tree_listing",
    "tree_walk",
]
