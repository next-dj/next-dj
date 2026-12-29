"""The hooks one block of project code leaves for its commit and for its failure."""

import logging
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import partial
from typing import cast

from django.db import connections
from django.db.transaction import TransactionManagementError


type Hook = Callable[[], object]
type HookFailed = Callable[[Hook, str | None, Exception], None]
"""Gets the hook, the alias whose commit ran it or `None`, and what it raised."""


logger = logging.getLogger(__name__)


class _RollbackHooks:
    """The rollback hooks of one block, taken until the block is over.

    A part of the block may come undone on its own, and its hooks then wait for the end
    of the block, whose transaction they stay out of.
    """

    __slots__ = ("_due", "_hooks", "over")

    def __init__(self) -> None:
        """Start with no hook."""
        self._hooks: list[Hook] = []
        self._due: set[int] = set()
        self.over = False

    def add(self, func: Hook) -> None:
        """Keep `func` behind the hooks added before it."""
        self._hooks.append(func)

    def part(self) -> Callable[[], None]:
        """Return what calls for the hooks added from here on, their part undone."""
        start = len(self._hooks)
        return lambda: self._due.update(range(start, len(self._hooks)))

    def run(self, failed: HookFailed | None, *, undone: bool) -> None:
        """Run the hooks called for, every one once the block is `undone`."""
        try:
            while self._hooks:
                func = self._hooks.pop()
                if undone or len(self._hooks) in self._due:
                    _run(func, None, failed)
        finally:
            self.over = True


_undoing: ContextVar[_RollbackHooks | None] = ContextVar(
    "next_rollback_hooks", default=None
)


@dataclass(slots=True)
class HookedBlock:
    """A block `block_hooks` runs, which tells once it is over what came of it."""

    undone: bool = False
    """Whether the work of the block is gone, by an exception, a commit or a mark.

    A process that ends after the commit undoes nothing, as the work is kept by then.
    """


def _taking() -> _RollbackHooks | None:
    """Return the hooks of the block under way, as a copied context may outlive it."""
    hooks = _undoing.get()
    return None if hooks is None or hooks.over else hooks


def on_rollback(func: Hook) -> None:
    """Run `func` if the block under way comes undone, the last hook first.

    That is a refusal, an exception, a failed commit, a block marked for rollback or an
    error boundary that takes back the part `func` was set in. A killed process runs no
    hook, so a refund that must happen needs a stored record.
    """
    hooks = _taking()
    if hooks is None:
        msg = (
            "on_rollback() works only inside a block that takes rollback hooks, a form "
            "action or a page that opens a transaction, and not in a deferred part."
        )
        raise TransactionManagementError(msg)
    hooks.add(func)


def part_hooks() -> Callable[[], None] | None:
    """Return what an undone part calls for its hooks, `None` outside a block."""
    hooks = _taking()
    return None if hooks is None else hooks.part()


def leave_block() -> None:
    """Take the calling context out of the block, as work with its own end needs."""
    _undoing.set(None)


@contextmanager
def block_hooks(
    block: AbstractContextManager[object], failed: HookFailed | None = None
) -> Generator[HookedBlock]:
    """Enter the transaction `block` and run its hooks, none raising into the answer.

    A hook that raises is logged and handed to `failed`. What the block yields tells
    once it is over whether its work was kept.
    """
    hooks = _RollbackHooks()
    token = _undoing.set(hooks)
    hooked = HookedBlock()
    closing = False
    try:
        with block:
            held = {
                connection.alias: len(connection.run_on_commit)
                for connection in connections.all(initialized_only=True)
            }
            yield hooked
            hooked.undone = _closed(held, failed)
            closing = True
    except BaseException as error:
        if not closing or isinstance(error, Exception):
            hooked.undone = True
        raise
    finally:
        hooks.run(failed, undone=hooked.undone)
        _undoing.reset(token)


def _closed(held: dict[str, int], failed: HookFailed | None) -> bool:
    """Keep each hook added since `held` from raising, and tell if the block is undone.

    Django drops each hook after the first that raises, and an error on one alias rolls
    back the next. A database error the block swallowed undoes it without an exception.
    """
    doomed = False
    for connection in connections.all(initialized_only=True):
        if connection.in_atomic_block and connection.needs_rollback:
            doomed = True
        hooks = cast("list[tuple[set[str], Hook, bool]]", connection.run_on_commit)
        if not hooks:
            continue
        alias = connection.alias
        start = held.get(alias, 0)
        hooks[start:] = [
            (savepoints, partial(_run, func, alias, failed), robust)
            for savepoints, func, robust in hooks[start:]
        ]
    return doomed


def _run(func: Hook, using: str | None, failed: HookFailed | None) -> None:
    """Run one hook, logging and handing over what it raises."""
    try:
        func()
    except Exception as error:
        event = "rollback" if using is None else f"commit on {using!r}"
        logger.exception("Hook %r raised after the %s", func, event)
        if failed is not None:
            failed(func, using, error)


__all__ = [
    "Hook",
    "HookFailed",
    "HookedBlock",
    "block_hooks",
    "leave_block",
    "on_rollback",
    "part_hooks",
]
