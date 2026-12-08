"""Lazy savepoints and view transactions that wait for the first statement they need."""

import threading
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager, ExitStack
from types import TracebackType
from typing import Final, Literal, Self, override

from django.db import DEFAULT_DB_ALIAS, Error, connections, transaction
from django.db.backends.base.base import BaseDatabaseWrapper

from next.caches import FORK, PerThread

from .statements import StatementKind, nests, statement_kind


WRITES: Final = "writes"
"""The `atomic` value that opens a transaction before the first write or commit hook."""

type AtomicMode = bool | Literal["writes"]

_NEVER: Final = StatementKind.WRITE + 1


def _opening_kind(atomic: AtomicMode) -> int:
    """Return the least statement kind that opens a transaction in autocommit."""
    if atomic is True:
        return StatementKind.READ
    if atomic is False:
        return _NEVER
    return StatementKind.WRITE


class _Block(transaction.Atomic):
    """A subtree's atomic block, which a durable block nests in as in the one below it.

    Django lets a durable block nest only in a test case's, so production still refuses.
    """

    def __init__(self, connection: BaseDatabaseWrapper) -> None:
        """Build the block on `connection`, a test case block when the one below is."""
        super().__init__(connection.alias, savepoint=True, durable=False)
        below = connection.atomic_blocks
        self._from_testcase: bool = bool(below) and getattr(
            below[-1], "_from_testcase", False
        )


class _Frame:
    """One protected subtree on one connection, and the atomic block it entered there.

    `broken` marks a subtree whose work its block cannot undo should the subtree fail.
    """

    __slots__ = ("acted", "block", "broken", "depth", "inside", "opens", "view")

    def __init__(self, opens: int, depth: int, *, inside: bool, view: bool) -> None:
        """Record the autocommit choice, the atomic depth and a view's own frame."""
        self.opens = opens
        self.depth = depth
        self.inside = inside
        self.view = view
        self.acted = False
        self.broken = False
        self.block: transaction.Atomic | None = None

    @property
    def holds(self) -> bool:
        """Whether the subtree entered a block, a savepoint or a transaction."""
        return self.block is not None


class _Guard:
    """The execute wrapper one connection carries while lazy savepoints are open on it.

    In a transaction the outermost subtree enters `atomic` at once, an inner one later.
    """

    __slots__ = ("busy", "connection", "frames", "pending")

    def __init__(self, connection: BaseDatabaseWrapper) -> None:
        """Start with no subtree to watch."""
        self.connection = connection
        self.frames: list[_Frame] = []
        self.pending = 0
        self.busy = False

    def __call__(
        self, execute: Callable[..., object], sql: object, *rest: object
    ) -> object:
        """Act for the waiting subtrees before the statement runs."""
        if not self.pending or self.busy:
            return execute(sql, *rest)
        kind = statement_kind(sql)
        if kind <= StatementKind.STANDALONE:
            return execute(sql, *rest)
        self.busy = True
        try:
            opening = self._act(kind, sql)
        finally:
            self.busy = False
        if opening is None:
            try:
                return execute(sql, *rest)
            except Error:
                self._broke()
                raise
        try:
            result = execute(sql, *rest)
        except BaseException as exc:
            self._abandon(opening, exc)
            raise
        return result

    def take(self) -> None:
        """Take what the waiting subtrees need before a commit hook, as a write does."""
        if self.pending and not self.busy:
            self.busy = True
            try:
                self._act(StatementKind.WRITE, None)
            finally:
                self.busy = False

    def push(self, frame: _Frame) -> None:
        """Start watching one more subtree, the innermost so far."""
        if frame.inside and not any(other.holds for other in self.frames):
            self.busy = True
            try:
                self._open(frame)
            finally:
                self.busy = False
        else:
            self.pending += 1
        self.frames.append(frame)

    @property
    def awaits(self) -> bool:
        """Whether a view transaction waits here in autocommit for its first write."""
        return any(
            frame.view and not frame.acted and not frame.inside for frame in self.frames
        )

    def _act(self, kind: StatementKind, sql: object) -> list[_Frame] | None:
        """Take what the waiting subtrees need, returning those opening a transaction.

        Inside one a write or a foreign savepoint takes a savepoint per waiting subtree.
        """
        connection = self.connection
        waiting = [frame for frame in self.frames if not frame.acted]
        if connection.in_atomic_block:
            if not transaction.get_rollback(using=connection.alias) and (
                kind is StatementKind.WRITE or nests(kind, sql)
            ):
                for frame in waiting:
                    if frame.inside:
                        self._enter(frame)
            return None
        if all(kind < frame.opens for frame in waiting):
            return None
        try:
            for frame in waiting:
                self._enter(frame)
        except BaseException as exc:
            self._abandon(waiting, exc)
            raise
        return waiting

    def _enter(self, frame: _Frame) -> None:
        """Enter the waiting subtree's block, unless a foreign one opened inside it.

        A block above it would leave first and take its savepoint, so it never enters.
        """
        if frame.inside and not self._clear(frame):
            frame.acted = frame.broken = True
        else:
            self._open(frame)
        self.pending -= 1

    def _open(self, frame: _Frame) -> None:
        """Enter the subtree's atomic block, a transaction or a savepoint in one."""
        block = _Block(self.connection)
        block.__enter__()
        frame.block = block
        frame.acted = True

    def _clear(self, frame: _Frame) -> bool:
        """Whether each block opened since `frame` was pushed is one a subtree holds."""
        held = {other.block for other in self.frames}
        return all(
            block in held for block in self.connection.atomic_blocks[frame.depth :]
        )

    def _broke(self) -> None:
        """Mark subtrees a failed statement left in a transaction they cannot undo."""
        if self.connection.in_atomic_block:
            for frame in self.frames:
                if self._lazy(frame):
                    frame.broken = True

    def _lazy(self, frame: _Frame) -> bool:
        """Whether `frame` waits for a write inside a subtree holding a savepoint."""
        return (
            frame.inside
            and not frame.acted
            and any(other.holds for other in self.frames)
        )

    def _abandon(self, frames: list[_Frame], exc: BaseException) -> None:
        """Roll back a transaction whose first statement failed, as autocommit would.

        The subtrees that acted for it exit innermost first, then wait for a statement.
        """
        try:
            with ExitStack() as stack:
                for frame in frames:
                    if frame.block is not None:
                        stack.callback(
                            frame.block.__exit__, type(exc), exc, exc.__traceback__
                        )
        finally:
            for frame in frames:
                if frame.acted:
                    frame.acted = False
                    frame.block = None
                    self.pending += 1

    def settle(self, frame: _Frame, *, failed: bool) -> None:
        """Keep or undo what the subtree did here, then stop watching it.

        A rollback that leaves the transaction doomed did not hold, the subtree broke.
        """
        if self._lazy(frame) and self._doomed():
            frame.broken = True
        block = frame.block
        try:
            if block is not None:
                block.__exit__(Exception if failed else None, None, None)
                frame.broken = frame.broken or (failed and self._doomed())
        finally:
            self.frames.remove(frame)
            if not frame.acted:
                self.pending -= 1

    def _doomed(self) -> bool:
        connection = self.connection
        return connection.in_atomic_block and transaction.get_rollback(
            using=connection.alias
        )


class _Watch:
    """The frames one handle pushed, one per connection it covers.

    A subtree that opens no transaction still nests in a view transaction yet to open.
    """

    __slots__ = ("entries", "opens", "view")

    def __init__(self, opens: int, *, view: bool = False) -> None:
        """Start covering no connection."""
        self.opens = opens
        self.view = view
        self.entries: dict[BaseDatabaseWrapper, tuple[_Guard, _Frame]] = {}

    def cover(self, session: "_Session", connection: BaseDatabaseWrapper) -> None:
        """Push a frame for `connection` unless it has one or the subtree needs none."""
        if connection in self.entries:
            return
        inside = connection.in_atomic_block
        if not inside and self.opens == _NEVER and not session.awaits(connection):
            return
        guard = session.guard(connection)
        depth = len(connection.atomic_blocks)
        frame = _Frame(self.opens, depth, inside=inside, view=self.view)
        guard.push(frame)
        self.entries[connection] = (guard, frame)

    @property
    def broken(self) -> bool:
        """Whether a transaction the subtree cannot roll back failed under it."""
        return any(frame.broken for _guard, frame in self.entries.values())

    def settle(self, *, failed: bool) -> None:
        """Keep or undo the subtree's work on each connection, the last one first."""
        entries = tuple(self.entries.values())
        if len(entries) == 1:
            guard, frame = entries[0]
            guard.settle(frame, failed=failed)
            return
        with ExitStack() as stack:
            for guard, frame in entries:
                stack.callback(guard.settle, frame, failed=failed)


class _Session:
    """The guards one thread carries while any lazy savepoint is open on it.

    Nested handles share it, so the wrappers go on and off once per outermost handle.
    """

    __slots__ = ("complete", "guards", "stack", "watches")

    def __init__(self) -> None:
        """Start with no guard installed."""
        self.guards: dict[BaseDatabaseWrapper, _Guard] = {}
        self.watches: list[_Watch] = []
        self.complete = False
        self.stack = ExitStack()

    def guard(self, connection: BaseDatabaseWrapper) -> _Guard:
        """Return the guard of `connection`, installing it on first use."""
        guard = self.guards.get(connection)
        if guard is None:
            guard = self.guards[connection] = _Guard(connection)
            self.stack.enter_context(connection.execute_wrapper(guard))
        return guard

    def awaits(self, connection: BaseDatabaseWrapper) -> bool:
        """Whether a view transaction waits on `connection` for its first write."""
        guard = self.guards.get(connection)
        return guard is not None and guard.awaits

    def guard_every(self) -> None:
        """Install a guard on every connection this thread holds."""
        if not self.complete:
            for connection in connections.all(initialized_only=True):
                self.guard(connection)
            self.complete = True

    def leave(self, watch: _Watch) -> None:
        """Forget one closed handle, removing every guard after the last one.

        A block that keeps the session leaves the guards on for the handles after it.
        """
        self.watches.remove(watch)
        if not self.watches and not _local.get().kept:
            self.close()

    def close(self) -> None:
        """Take every guard off and stop being the session of this thread."""
        _local.get().session = None
        self.stack.close()


class _Local:
    """The lazy savepoint session of one thread and the blocks that keep it."""

    __slots__ = ("kept", "session")

    def __init__(self) -> None:
        """Hold no session and no keeping block on a new thread."""
        self.session: _Session | None = None
        self.kept = 0


_local = PerThread(_Local, depends=(FORK,))


class _Kept:
    """The block one render keeps its lazy savepoint session through."""

    __slots__ = ()

    def __enter__(self) -> None:
        """Count one more block that keeps the session of this thread."""
        _local.get().kept += 1

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the session once no block keeps it and no handle is open in it."""
        local = _local.get()
        local.kept -= 1
        session = local.session
        if session is not None and not local.kept and not session.watches:
            session.close()


_KEPT: Final = _Kept()


def keep_savepoints() -> AbstractContextManager[None]:
    """Keep the guards of the lazy savepoints on between the handles of one block.

    Sibling subtrees then share one session, so each handle after the first pushes a
    frame and installs nothing. It opens no session, the first handle inside does.
    """
    return _KEPT


def cover_new_connection(*, connection: BaseDatabaseWrapper, **_: object) -> None:
    """Cover a connection this thread opens while a handle watches every connection."""
    session = _local.get().session
    if session is None or not session.complete or connection in session.guards:
        return
    if all(held is not connection for held in connections.all(initialized_only=True)):
        return
    session.guard(connection)
    for watch in session.watches:
        if not watch.view:
            watch.cover(session, connection)


def on_commit(
    func: Callable[[], object], using: str | None = None, *, robust: bool = False
) -> None:
    """Register `func` as `transaction.on_commit` does, opening a waiting transaction.

    A subtree or a `"writes"` view still waiting on the alias takes what a write would.
    """
    session = _local.get().session
    if session is not None:
        guard = session.guards.get(connections[using or DEFAULT_DB_ALIAS])
        if guard is not None:
            guard.take()
    transaction.on_commit(func, using=using, robust=robust)


def awaits_write(connection: BaseDatabaseWrapper) -> bool:
    """Whether a view transaction on this thread waits on `connection` to open."""
    session = _local.get().session
    return session is not None and session.awaits(connection)


class LazySavepoint:
    """Protect one subtree, nested in the atomic blocks around it as `atomic` nests.

    In autocommit it waits for the statement it needs, so a quiet subtree costs none.
    """

    __slots__ = ("_aliases", "_closed", "_session", "_thread", "_watch")

    _session: _Session

    def __init__(
        self, aliases: Iterable[str] = (), *, atomic: AtomicMode = WRITES
    ) -> None:
        """Hold the aliases found inside an atomic block and the autocommit choice."""
        self._aliases = tuple(aliases)
        self._watch = self._watching(atomic)
        self._closed = False
        self._thread = 0

    def __enter__(self) -> Self:
        """Watch the given aliases, and every connection unless `atomic` is False."""
        self._thread = threading.get_ident()
        local = _local.get()
        session = local.session
        if session is None:
            session = local.session = _Session()
        self._session = session
        session.watches.append(self._watch)
        try:
            self._cover(session)
        except BaseException:
            self._close(failed=True)
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Keep the subtree's work on a clean exit and undo it on an exception."""
        self._close(failed=exc_type is not None)

    def rollback(self) -> bool:
        """Undo what the subtree wrote, telling whether the outer transaction is usable.

        It is not when a statement failed before the subtree took its own savepoint.
        """
        self._close(failed=True)
        return not self._watch.broken

    def _watching(self, atomic: AtomicMode) -> _Watch:
        return _Watch(_opening_kind(atomic))

    def _cover(self, session: _Session) -> None:
        watch = self._watch
        for alias in self._aliases:
            watch.cover(session, connections[alias])
        if watch.opens != _NEVER:
            session.guard_every()
            for connection in tuple(session.guards):
                watch.cover(session, connection)

    def _close(self, *, failed: bool) -> None:
        if self._closed:
            return
        if threading.get_ident() != self._thread:
            msg = "A lazy savepoint must be closed on the thread that opened it."
            raise RuntimeError(msg)
        self._closed = True
        try:
            self._watch.settle(failed=failed)
        finally:
            self._session.leave(self._watch)


class LazyAtomic(LazySavepoint):
    """Run a view in a transaction on each alias, opened before its first write there.

    Reads before it run in autocommit, so a view that writes nothing opens nothing.
    """

    __slots__ = ()

    def __init__(self, aliases: Iterable[str]) -> None:
        """Hold the aliases, the first one settling first as nested blocks settle."""
        super().__init__(tuple(aliases)[::-1])

    @override
    def _watching(self, atomic: AtomicMode) -> _Watch:
        return _Watch(_opening_kind(atomic), view=True)

    @override
    def _cover(self, session: _Session) -> None:
        for alias in self._aliases:
            self._watch.cover(session, connections[alias])


__all__ = [
    "WRITES",
    "AtomicMode",
    "LazyAtomic",
    "LazySavepoint",
    "awaits_write",
    "cover_new_connection",
    "keep_savepoints",
    "on_commit",
]
