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

_undoing: ContextVar[list[Hook] | None] = ContextVar(
    "next_rollback_hooks", default=None
)


@dataclass(slots=True)
class HookedBlock:
    """A block `block_hooks` runs, which tells once it is over what came of it."""

    undone: bool = False
    """Whether the work of the block is gone, by an exception, a commit or a mark.

    A process that ends after the commit undoes nothing, as the work is kept by then.
    """


def on_rollback(func: Hook) -> None:
    """Run `func` if the block under way comes undone, the last hook first.

    That is a refusal, an exception, a failed commit or a block marked for rollback. A
    killed process runs no hook, so a refund that must happen needs a stored record.
    """
    hooks = _undoing.get()
    if hooks is None:
        msg = (
            "on_rollback() works only inside a block that takes rollback hooks, such "
            "as a form action, and in the thread that runs the block."
        )
        raise TransactionManagementError(msg)
    hooks.append(func)


@contextmanager
def block_hooks(
    block: AbstractContextManager[object], failed: HookFailed
) -> Generator[HookedBlock]:
    """Enter the transaction `block` and run its hooks, none raising into the answer.

    What it yields tells once the block is over whether its work was kept.
    """
    hooks: list[Hook] = []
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
        while hooked.undone and hooks:
            _run(hooks.pop(), None, failed)
        _undoing.reset(token)


def _closed(held: dict[str, int], failed: HookFailed) -> bool:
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


def _run(func: Hook, using: str | None, failed: HookFailed) -> None:
    """Run one hook, logging and handing over what it raises."""
    try:
        func()
    except Exception as error:
        event = "rollback" if using is None else f"commit on {using!r}"
        logger.exception("Hook %r raised after the %s", func, event)
        failed(func, using, error)


__all__ = ["Hook", "HookFailed", "HookedBlock", "block_hooks", "on_rollback"]
