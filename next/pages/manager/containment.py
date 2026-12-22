"""How a page contains a failure of its callables in the boundary that holds it."""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, NamedTuple

from next.boundaries.failures import shown_source
from next.boundaries.protection import aguarded, guarded, protect
from next.boundaries.scope import current
from next.deps.runner import run_on_request_thread
from next.pages.boundaries import Caught, catching, holder
from next.pages.graph import Phase, blaming, merged
from next.transactions.policy import probe_atomic_aliases


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from next.boundaries.protection import Protection
    from next.boundaries.scope import Render
    from next.pages.context import ContextResult
    from next.pages.graph import Blame, ContextGraph
    from next.pages.loaders import BoundaryChain, ErrorBoundary
    from next.pages.registry import PageContextRegistry


class Levels(NamedTuple):
    """What a run of the callables of a page level by level splits and blames."""

    chain: BoundaryChain
    file_path: Path
    graph: ContextGraph
    blamed: Blame

    def merged(self, found: dict[int, object] | Caught) -> ContextResult | Caught:
        """Return the context the results of the run merge into, a failure as it is."""
        if isinstance(found, Caught):
            return found
        return merged(self.graph, self.file_path, found)


class PageContainment:
    """Run a part of a page render inside the page boundaries of its chain.

    Inside a transaction a boundary level shares one savepoint with its template part.
    """

    _context_manager: PageContextRegistry

    def _failed_level(self, file_path: Path, blamed: Blame) -> int:
        """Return how many directories up the failed callable sits, `-1` for none."""
        return blamed.level(self._context_manager.inherited_levels(file_path))

    def _caught(
        self, exc: Exception, chain: BoundaryChain, file_path: Path, blamed: Blame
    ) -> Caught | None:
        """Return the boundary of `chain` that holds `exc`, `None` for none."""
        guard = catching(chain, exc, self._failed_level(file_path, blamed))
        return None if guard is None else Caught(guard, exc)

    def _contained[T](
        self,
        chain: BoundaryChain,
        file_path: Path,
        blamed: Blame,
        work: Callable[[], T],
    ) -> T | Caught:
        """Return what `work` returns, or the boundary of `chain` holding its failure.

        The protection undoes what the failed part wrote, as the template boundaries do.
        """
        return guarded(protect(), work, self._caught, chain, file_path, blamed)

    async def _acontained[T](
        self, chain: BoundaryChain, file_path: Path, blamed: Blame, work: Awaitable[T]
    ) -> T | Caught:
        """Await `work` as `_contained` runs it, the savepoint on the request thread."""
        return await aguarded(work, self._caught, chain, file_path, blamed)

    async def acontain[T](
        self, chain: BoundaryChain, file_path: Path, work: Awaitable[T]
    ) -> T | Caught:
        """Await `work`, or return the boundary of `chain` that contains its failure."""
        with blaming() as blamed:
            return await self._acontained(chain, file_path, blamed, work)

    def holding(self, chain: BoundaryChain) -> Render | None:
        """Return the render that holds a savepoint per boundary level, `None` for none.

        Only a render inside a transaction holds them, as autocommit has none to take.
        """
        if not chain.errors:
            return None
        state = current()
        if state is None or not probe_atomic_aliases():
            return None
        return state

    def _levelled(
        self, levels: Levels
    ) -> tuple[tuple[ErrorBoundary | None, frozenset[int]], ...]:
        """Split the steps by the boundary that holds their failure, outermost first.

        No step moves ahead of an earlier one, as an intercept runs its target first.
        """
        inherited = self._context_manager.inherited_levels(levels.file_path)
        errors = levels.chain.errors
        guards = (None, *reversed(errors))
        bands: tuple[set[int], ...] = tuple(set() for _ in guards)
        reached = 0
        for index, step in enumerate(levels.graph.steps):
            group = step.group
            level = inherited[group] if 0 <= group < len(inherited) else -1
            reached = max(reached, guards.index(holder(errors, level)))
            bands[reached].add(index)
        return tuple(zip(guards, map(frozenset, bands), strict=True))

    def _settled(
        self,
        exc: Exception,
        levels: Levels,
        opened: list[tuple[ErrorBoundary, Protection]],
    ) -> Caught | None:
        """Undo `opened` outward until one holds, and return the boundary showing `exc`.

        A level whose undo did not hold leaves the failure to the one around it.
        """
        undone = next((guard for guard, held in reversed(opened) if held.undo()), None)
        if undone is None:
            return None
        caught = self._caught(exc, levels.chain, levels.file_path, levels.blamed)
        if caught is None or caught.boundary.level >= undone.level:
            return caught
        return replace(caught, boundary=undone)

    def held_steps(
        self,
        state: Render,
        levels: Levels,
        run: Callable[[Phase], dict[int, object]],
        shape: Phase,
    ) -> dict[int, object] | Caught:
        """Run the steps `shape` selects level by level, each level in its savepoint.

        A failure undoes its level and the ones inside it, the levels above stay held.
        """
        held = state.holding()
        results: dict[int, object] = {}
        opened: list[tuple[ErrorBoundary, Protection]] = []
        try:
            for guard, steps in self._levelled(levels):
                if guard is not None:
                    opened.append((guard, held.open(shown_source(guard.source))))
                chosen = steps & shape.selected
                if chosen:
                    results.update(run(Phase(chosen, dict(results), shape.timings)))
        except Exception as exc:
            caught = self._settled(exc, levels, opened)
            if caught is None:
                raise
            return caught
        return results

    async def aheld_steps(
        self,
        state: Render,
        levels: Levels,
        run: Callable[[Phase], Awaitable[dict[int, object]]],
        shape: Phase,
    ) -> dict[int, object] | Caught:
        """Await what `held_steps` runs, each savepoint opened on the request thread."""
        held = state.holding()
        results: dict[int, object] = {}
        opened: list[tuple[ErrorBoundary, Protection]] = []
        try:
            for guard, steps in self._levelled(levels):
                if guard is not None:
                    source = shown_source(guard.source)
                    level = await run_on_request_thread(partial(held.open, source))
                    opened.append((guard, level))
                chosen = steps & shape.selected
                if chosen:
                    phase = Phase(chosen, dict(results), shape.timings)
                    results.update(await run(phase))
        except Exception as exc:
            settle = partial(self._settled, exc, levels, opened)
            caught = await run_on_request_thread(settle)
            if caught is None:
                raise
            return caught
        return results


__all__ = ["Levels", "PageContainment"]
