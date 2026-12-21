"""How a page contains a failure of its callables in the boundary that holds it."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, NamedTuple

from next.boundaries.failures import shown_source
from next.boundaries.protection import aguarded, guarded, protect
from next.boundaries.scope import current
from next.deps.runner import run_on_request_thread
from next.pages.boundaries import Caught, catching, holder
from next.pages.graph import Phase, blaming
from next.transactions.policy import probe_atomic_aliases


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from next.boundaries.protection import Protection
    from next.boundaries.scope import Render
    from next.pages.graph import Blame, ContextGraph
    from next.pages.loaders import BoundaryChain, ErrorBoundary
    from next.pages.registry import PageContextRegistry


class Levels(NamedTuple):
    """What a run of the callables of a page level by level splits and blames."""

    chain: BoundaryChain
    file_path: Path
    graph: ContextGraph
    blamed: Blame


class PageContainment:
    """Run a part of a page render inside the page boundaries of its chain.

    Inside a transaction each boundary level opens its savepoint before its callables
    run, and its template part takes the savepoint over.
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

        Every boundary of the chain comes in, one that holds no step too.
        """
        inherited = self._context_manager.inherited_levels(levels.file_path)
        errors = levels.chain.errors
        bands: dict[ErrorBoundary | None, set[int]] = {
            guard: set() for guard in (None, *reversed(errors))
        }
        for index, step in enumerate(levels.graph.steps):
            group = step.group
            level = inherited[group] if 0 <= group < len(inherited) else -1
            bands[holder(errors, level)].add(index)
        return tuple((guard, frozenset(steps)) for guard, steps in bands.items())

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
        level: Protection | None = None
        try:
            for guard, steps in self._levelled(levels):
                if guard is not None:
                    level = held.open(shown_source(guard.source))
                chosen = steps & shape.selected
                if chosen:
                    results.update(run(Phase(chosen, dict(results), shape.timings)))
        except Exception as exc:
            if level is None or not level.undo():
                raise
            caught = self._caught(exc, levels.chain, levels.file_path, levels.blamed)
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
        level: Protection | None = None
        try:
            for guard, steps in self._levelled(levels):
                if guard is not None:
                    source = shown_source(guard.source)
                    level = await run_on_request_thread(partial(held.open, source))
                chosen = steps & shape.selected
                if chosen:
                    phase = Phase(chosen, dict(results), shape.timings)
                    results.update(await run(phase))
        except Exception as exc:
            if level is None or not await run_on_request_thread(level.undo):
                raise
            caught = self._caught(exc, levels.chain, levels.file_path, levels.blamed)
            if caught is None:
                raise
            return caught
        return results


__all__ = ["Levels", "PageContainment"]
