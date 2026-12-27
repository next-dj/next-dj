"""The `page.py` files whose declarations a render of one page runs, outermost first.

The line of an intercept depends on the intercept table, so it stays out of `paths`.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from itertools import takewhile
from operator import eq
from typing import TYPE_CHECKING

from next.caches import ROUTES, PageCache
from next.grammar import captured_names, is_intercept_name, is_route_group
from next.intercept import intercepts

from .paths import page_path_info


if TYPE_CHECKING:
    from pathlib import Path


class LineRole(StrEnum):
    """What one `page.py` of a line gives the render of the page."""

    INHERITED = "inherited"
    """Its inheritable declarations, as an ancestor page gives them."""

    BASE = "base"
    """Every declaration, as the target an intercept serves over renders them itself."""

    OWN = "own"
    """Every declaration of the rendered page itself."""


@dataclass(frozen=True, slots=True)
class LinePage:
    """One `page.py` of a line, which need not exist on disk.

    `level` counts the directories up to it, `-1` contains a failure as the page's own.
    """

    file: Path
    level: int
    role: LineRole


@dataclass(frozen=True, slots=True)
class HostSection:
    """The files above a marked directory, whose checks answer for its intercepts.

    `pages` leads with the outermost. Of the URL kwargs, only the URL of the section
    captures the `lost` ones and only the URL of the target the `foreign` ones.
    """

    pages: tuple[LinePage, ...]
    lost: frozenset[str]
    foreign: frozenset[str]

    @property
    def file(self) -> Path:
        """Return the nearest of its files, whose page the section serves."""
        return self.pages[-1].file


@dataclass(frozen=True, slots=True)
class Lineage:
    """The line of one page, outermost first and the page itself last.

    `target` names the page an intercept serves over, `None` for a routed page, and
    `section` the files above its marker, which give it their checks and no context.
    """

    pages: tuple[LinePage, ...]
    target: Path | None
    section: HostSection | None = None


# Bounded since a router may name page paths without end, stamped by the table version.
_LINES: PageCache[Path, tuple[int, Lineage]] = PageCache(depends=(ROUTES,))


def lineage(file_path: Path) -> Lineage:
    """Return the line of `file_path`, built again once the intercept table changed.

    An intercept runs its target line at its own level, then the pages below its marker.
    """
    version = intercepts.version
    held = _LINES.get(file_path)
    if held is not None and held[0] == version:
        return held[1]
    line = _build(file_path)
    _LINES[file_path] = (version, line)
    return line


def _build(file_path: Path) -> Lineage:
    """Read the line of `file_path` off its path facts and the intercept table.

    An intercept with no marked directory above it carries no page of its path.
    """
    chain = page_path_info(file_path).ancestors
    own = LinePage(file_path, -1, LineRole.OWN)
    rule = intercepts.rule_for(file_path)
    if rule is None:
        return Lineage((*_ancestors(chain, len(chain)), own), None)
    target = rule.target_file
    above = page_path_info(target).ancestors[:0:-1]
    base = tuple(LinePage(path, -1, LineRole.INHERITED) for path in above)
    marked = sum(1 for _ in takewhile(_unmarked, chain))
    carried = _ancestors(chain, marked) if marked < len(chain) else ()
    line = (*base, LinePage(target, -1, LineRole.BASE), *carried, own)
    return Lineage(line, target, _section(chain[marked + 1 :], target))


def _section(above: tuple[Path, ...], target: Path) -> HostSection | None:
    """Return the section of an intercept over the files `above` its marker, if any.

    A segment both URLs start with holds one value for both, so its kwarg is shared.
    """
    if not above:
        return None
    held, aimed = _segments(above[0]), _segments(target)
    same = sum(takewhile(bool, map(eq, held, aimed)))
    pages = tuple(LinePage(path, -1, LineRole.INHERITED) for path in reversed(above))
    lost = frozenset(captured_names("/".join(held[same:])))
    foreign = frozenset(captured_names("/".join(aimed[same:])))
    return HostSection(pages, lost, foreign)


def _segments(file: Path) -> tuple[str, ...]:
    """Return the directories of `file` its URL shows, the route groups left out."""
    return tuple(name for name in file.parent.parts if not is_route_group(name))


def _ancestors(chain: tuple[Path, ...], depth: int) -> tuple[LinePage, ...]:
    """Return up to `depth` ancestors of the page heading `chain`, outermost first."""
    return tuple(
        LinePage(chain[level], level, LineRole.INHERITED)
        for level in range(min(depth, len(chain) - 1), 0, -1)
    )


def _unmarked(path: Path) -> bool:
    """Return whether the `page.py` at `path` sits below the marked directory."""
    return not is_intercept_name(path.parent.name)


__all__ = ["HostSection", "LinePage", "LineRole", "Lineage", "lineage"]
