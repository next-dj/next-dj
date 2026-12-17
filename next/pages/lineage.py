"""The `page.py` files whose declarations a render of one page runs, outermost first.

The line of an intercept depends on the intercept table, so it stays out of `paths`.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from itertools import takewhile
from typing import TYPE_CHECKING

from next.caches import ROUTES, PageCache
from next.grammar import is_intercept_name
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
class Lineage:
    """The line of one page, outermost first and the page itself last.

    `target` names the page an intercept serves over, `None` for a routed page.
    """

    pages: tuple[LinePage, ...]
    target: Path | None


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
    return Lineage((*base, LinePage(target, -1, LineRole.BASE), *carried, own), target)


def _ancestors(chain: tuple[Path, ...], depth: int) -> tuple[LinePage, ...]:
    """Return up to `depth` ancestors of the page heading `chain`, outermost first."""
    return tuple(
        LinePage(chain[level], level, LineRole.INHERITED)
        for level in range(min(depth, len(chain) - 1), 0, -1)
    )


def _unmarked(path: Path) -> bool:
    """Return whether the `page.py` at `path` sits below the marked directory."""
    return not is_intercept_name(path.parent.name)


__all__ = ["LinePage", "LineRole", "Lineage", "lineage"]
