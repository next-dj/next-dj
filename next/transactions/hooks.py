"""The hooks one block of project code leaves for its commit and for its failure."""

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from contextvars import ContextVar, Token
from functools import partial
from types import TracebackType
from typing import Self, cast

from django.db import connections
from django.db.transaction import TransactionManagementError


type Hook = Callable[[], object]
type HookFailed = Callable[[Hook, str | None, Exception], None]
"""Gets the hook, the alias whose commit ran it or `None`, and what it raised."""


logger = logging.getLogger(__name__)


class HookedBlock:
    """The transaction `block` with the hooks set in it, none raising into the answer.

    A hook that raises is logged and handed to `failed`. A part of the block may come
    undone on its own, and its rollback hooks then wait for the end of the block, whose
    transaction they stay out of.
    """

    __slots__ = (
        "_block",
        "_due",
        "_failed",
        "_held",
        "_hooks",
        "_token",
        "over",
        "undone",
    )

    _token: "Token[HookedBlock | None]"

    def __init__(
        self, block: AbstractContextManager[object], failed: HookFailed | None = None
    ) -> None:
        """Hold the transaction to enter and what hears of a hook that raised.

        `undone` tells once the block is `over` whether its work is gone, by an
        exception, a commit or a mark. A process that ends after the commit undoes
        nothing, as the work is kept by then.
        """
        self._block = block
        self._failed = failed
        self._hooks: list[Hook] = []
        self._due: set[int] = set()
        self._held: dict[str, int] = {}
        self.over = False
        self.undone = False

    def __enter__(self) -> Self:
        """Count the commit hooks set around the transaction, then enter it."""
        for connection in connections.all(initialized_only=True):
            if connection.run_on_commit:
                self._held[connection.alias] = len(connection.run_on_commit)
        self._token = _under_way.set(self)
        try:
            self._block.__enter__()
        except BaseException:
            self._end(undone=True)
            raise
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> bool | None:
        """Leave the transaction, then run the rollback hooks called for."""
        undone = error is not None
        if not undone:
            try:
                undone = self._guard()
            except BaseException as raised:
                self.__exit__(type(raised), raised, raised.__traceback__)
                raise
        try:
            return self._block.__exit__(kind, error, trace)
        except Exception:
            undone = True
            raise
        finally:
            self._end(undone=undone)

    def add(self, func: Hook) -> None:
        """Keep the rollback hook `func` behind those added before it."""
        self._hooks.append(func)

    def part(self) -> Callable[[], None]:
        """Return what calls for the hooks added from here on, their part undone."""
        start = len(self._hooks)
        return lambda: self._due.update(range(start, len(self._hooks)))

    def _guard(self) -> bool:
        """Keep each commit hook of the block from raising, and tell if it is undone.

        Django drops each hook after the first that raises, and an error on one alias
        rolls back the next. A swallowed database error undoes it without an exception.
        """
        doomed = False
        for connection in connections.all(initialized_only=True):
            if connection.in_atomic_block and connection.needs_rollback:
                doomed = True
            hooks = cast("list[tuple[set[str], Hook, bool]]", connection.run_on_commit)
            if not hooks:
                continue
            alias = connection.alias
            start = self._held.get(alias, 0)
            hooks[start:] = [
                (savepoints, partial(_run, func, alias, self._failed), robust)
                for savepoints, func, robust in hooks[start:]
            ]
        return doomed

    def _end(self, *, undone: bool) -> None:
        """Run the rollback hooks called for, every one once the block is `undone`."""
        self.undone = undone
        try:
            while self._hooks:
                func = self._hooks.pop()
                if undone or len(self._hooks) in self._due:
                    _run(func, None, self._failed)
        finally:
            self.over = True
            _under_way.reset(self._token)


_under_way: ContextVar[HookedBlock | None] = ContextVar(
    "next_hooked_block", default=None
)


def _taking() -> HookedBlock | None:
    """Return the block under way, as a copied context may outlive it."""
    block = _under_way.get()
    return None if block is None or block.over else block


def on_rollback(func: Hook) -> None:
    """Run `func` if the block under way comes undone, the last hook first.

    That is a refusal, an exception, a failed commit, a block marked for rollback or an
    error boundary that takes back the part `func` was set in. A killed process runs no
    hook, so a refund that must happen needs a stored record.
    """
    block = _taking()
    if block is None:
        msg = (
            "on_rollback() works only inside a block that takes rollback hooks, a form "
            "action or a page that opens a transaction, and not in a deferred part."
        )
        raise TransactionManagementError(msg)
    block.add(func)


def part_hooks() -> Callable[[], None] | None:
    """Return what an undone part calls for its hooks, `None` outside a block."""
    block = _taking()
    return None if block is None else block.part()


def leave_block() -> None:
    """Take the calling context out of the block, as work with its own end needs."""
    _under_way.set(None)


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
    "leave_block",
    "on_rollback",
    "part_hooks",
]
