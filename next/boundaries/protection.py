"""The savepoint and the journal mark a guarded subtree keeps or undoes."""

from __future__ import annotations

from typing import TYPE_CHECKING, Concatenate

from next.deps.runner import run_on_request_thread
from next.transactions.hooks import part_hooks
from next.transactions.policy import probe_atomic_aliases
from next.transactions.savepoints import LazySavepoint


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from next.assets.collector import AssetCollector


class Protection:
    """The savepoint and the collector mark of one guarded subtree, in that order.

    Outside a transaction there is no savepoint, as autocommit has nothing to undo.
    """

    __slots__ = ("_collector", "_held", "_hooks", "_mark", "_savepoint")

    def __init__(
        self,
        savepoint: LazySavepoint | None,
        collector: AssetCollector | None,
        mark: int,
        hooks: Callable[[], None] | None,
    ) -> None:
        """Hold what `open` took, and what calls for the `on_rollback` hooks."""
        self._savepoint = savepoint
        self._collector = collector
        self._mark = mark
        self._hooks = hooks
        self._held: Held | None = None

    @classmethod
    def open(cls, collector: AssetCollector | None) -> Protection:
        """Open a savepoint in the transactions on the thread, then mark the journal."""
        aliases, hooks = probe_atomic_aliases(), part_hooks()
        savepoint = None
        if aliases:
            savepoint = LazySavepoint(aliases, lost=hooks)
            savepoint.__enter__()
        mark = 0 if collector is None else collector.mark()
        return cls(savepoint, collector, mark, hooks)

    def keep(self) -> None:
        """Release the savepoint, then the mark, keeping what the subtree did."""
        try:
            self._close_inner(failed=False)
        except BaseException:
            self._roll_back()
            raise
        try:
            if self._savepoint is not None:
                self._savepoint.__exit__(None, None, None)
        finally:
            if self._collector is not None:
                self._collector.release()

    def undo(self) -> bool:
        """Roll back the savepoint, then the journal, telling whether the undo held.

        A subtree whose transaction failed before its savepoint leaves it to the next.
        """
        try:
            self._close_inner(failed=True)
        finally:
            undone = self._roll_back()
        return undone

    def _close_inner(self, *, failed: bool) -> None:
        """Leave the ones held, closing first those opened inside this one."""
        held, self._held = self._held, None
        if held is not None:
            held.leave(self, failed=failed)

    def _roll_back(self) -> bool:
        """Undo the writes and the journal, then call for the `on_rollback` hooks."""
        try:
            undone = self._savepoint is None or self._savepoint.rollback()
        finally:
            if self._collector is not None:
                self._collector.rollback(self._mark)
        if undone and self._hooks is not None:
            self._hooks()
        return undone

    def bind(self, held: Held) -> None:
        """Let `held` close the protections opened inside this one before it closes."""
        self._held = held

    def claim(self, collector: AssetCollector | None) -> None:
        """Mark the journal of the template part that takes the protection over."""
        if collector is not None:
            self._collector = collector
            self._mark = collector.mark()


class Held:
    """The protections a render opened ahead of their template parts, outermost first.

    A part that takes one over shares its savepoint with the callables that ran in it.
    """

    __slots__ = ("_open",)

    def __init__(self) -> None:
        """Hold no protection yet."""
        self._open: list[tuple[str, Protection]] = []

    def open(self, key: str) -> Protection:
        """Open the protection of the part `key` names, inside the ones held."""
        protection = Protection.open(None)
        protection.bind(self)
        self._open.append((key, protection))
        return protection

    def claim(self, key: str, collector: AssetCollector | None) -> Protection | None:
        """Return the innermost protection held for `key`, marking the journal."""
        for held, protection in reversed(self._open):
            if held == key:
                protection.claim(collector)
                return protection
        return None

    def keep(self, key: str | None = None) -> None:
        """Keep the part `key` names and the ones inside it, or every part held."""
        for held, protection in self._open:
            if key is None or held == key:
                protection.keep()
                return

    def leave(self, closing: Protection, *, failed: bool) -> None:
        """Forget `closing` and close the protection held right inside it, if any."""
        index = next(i for i, (_, held) in enumerate(self._open) if held is closing)
        del self._open[index]
        if index < len(self._open):
            _finish(self._open[index][1], failed=failed)

    def close(self, *, failed: bool) -> None:
        """Close what no part took over, the innermost first."""
        if self._open:
            _finish(self._open[0][1], failed=failed)


def _finish(protection: Protection, *, failed: bool) -> None:
    """Undo or keep `protection`, which first closes the ones held inside it."""
    if failed:
        protection.undo()
    else:
        protection.keep()


def protect(collector: AssetCollector | None = None) -> Protection:
    """Open the savepoint and the journal mark `guarded` keeps or undoes for a part."""
    return Protection.open(collector)


def guarded[T, H, **P](
    protection: Protection,
    work: Callable[[], T],
    hold: Callable[Concatenate[Exception, P], H | None],
    *args: P.args,
    **kwargs: P.kwargs,
) -> T | H:
    """Return what `work` returns, else what `hold` makes of its failure once undone.

    A failure `hold` answers `None` for, or whose rollback did not hold, propagates.
    """
    try:
        result = work()
    except Exception as exc:
        held = hold(exc, *args, **kwargs) if protection.undo() else None
        if held is None:
            raise
        return held
    except BaseException:
        protection.undo()
        raise
    protection.keep()
    return result


async def aguarded[T, H, **P](
    work: Awaitable[T],
    hold: Callable[Concatenate[Exception, P], H | None],
    *args: P.args,
    **kwargs: P.kwargs,
) -> T | H:
    """Await what `guarded` runs, the protection kept on the thread of the request.

    Every blocking segment of the work runs there, so the savepoint covers it.
    """
    protection = await run_on_request_thread(protect)
    try:
        result = await work
    except Exception as exc:
        undone = await run_on_request_thread(protection.undo)
        held = hold(exc, *args, **kwargs) if undone else None
        if held is None:
            raise
        return held
    except BaseException:
        await run_on_request_thread(protection.undo)
        raise
    await run_on_request_thread(protection.keep)
    return result


__all__ = ["Held", "Protection", "aguarded", "guarded", "protect"]
