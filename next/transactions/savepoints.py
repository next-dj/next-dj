"""Lazy savepoints and view transactions that wait for the first statement they need."""

import threading
from collections.abc import Callable, Generator, Iterable
from contextlib import AbstractContextManager, ExitStack, contextmanager
from functools import partial
from types import TracebackType
from typing import Final, Literal, Self, override

from django.db import DEFAULT_DB_ALIAS, Error, connections, transaction
from django.db.backends.base.base import BaseDatabaseWrapper

from next.bridge.atomic import InheritingAtomic
from next.caches import FORK, PerThread
from next.connections import wrapping

from .statements import StatementKind, nests, statement_kind


WRITES: Final = "writes"
"""The `atomic` value that opens a transaction before the first write or commit hook."""

type AtomicMode = bool | Literal["writes"]


class _Frame:
    """One protected subtree, or one transaction to come, on one connection.

    A transaction to come opens at the first statement of kind `opens`, a subtree never.
    """

    __slots__ = (
        "acted",
        "block",
        "broken",
        "depth",
        "inside",
        "kept",
        "lost",
        "opened",
        "opens",
    )

    def __init__(
        self,
        depth: int,
        *,
        inside: bool,
        opens: StatementKind | None,
        opened: Callable[[], None] | None,
        lost: Callable[[], None] | None,
    ) -> None:
        """Record the atomic depth, the kind that opens it and what runs as it opens.

        `lost` runs as a database error the subtree caught takes its writes back.
        """
        self.depth = depth
        self.inside = inside
        self.opens = opens
        self.opened = opened
        self.lost = lost
        self.acted = False
        self.broken = False
        self.kept = False
        self.block: transaction.Atomic | None = None

    @property
    def holds(self) -> bool:
        """Whether the frame entered a block, a savepoint or a transaction."""
        return self.block is not None

    @property
    def nests(self) -> bool:
        """Whether the frame holds a savepoint inside a transaction."""
        return self.inside and self.block is not None

    @property
    def awaits(self) -> bool:
        """Whether the frame is a transaction to come still waiting in autocommit."""
        return self.opens is not None and not self.acted and not self.inside

    def due(self, kind: StatementKind) -> bool:
        """Whether a statement of `kind` opens the transaction to come."""
        opens = self.opens
        return opens is not None and kind >= opens and self.awaits


class _Opening:
    """What one statement made the waiting frames enter, undone if it fails.

    `moved` holds the subtrees the opened transaction now holds inside it.
    """

    __slots__ = ("entered", "moved")

    def __init__(self) -> None:
        """Start before any frame entered."""
        self.entered: list[_Frame] = []
        self.moved: list[_Frame] = []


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
        """Act for the waiting frames before the statement runs."""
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
            return execute(sql, *rest)
        except BaseException as exc:
            self._abandon(opening, exc)
            raise

    def take(self) -> None:
        """Take what the waiting frames need before a commit hook, as a write does."""
        if self.pending and not self.busy:
            self.busy = True
            try:
                self._act(StatementKind.WRITE, None)
            finally:
                self.busy = False

    def push(self, frame: _Frame) -> None:
        """Start watching one more frame, the innermost so far."""
        if frame.inside and not any(other.nests for other in self.frames):
            self._hold(frame)
        else:
            self.pending += 1
        self.frames.append(frame)

    def _hold(self, frame: _Frame) -> None:
        """Take the savepoint of the outermost subtree at once, past the guard."""
        self.busy = True
        try:
            self._open(frame)
        finally:
            self.busy = False

    @property
    def awaits(self) -> bool:
        """Whether a transaction to come waits here in autocommit."""
        return any(frame.awaits for frame in self.frames)

    def _act(self, kind: StatementKind, sql: object) -> _Opening | None:
        """Take what the waiting frames need, returning what opened a transaction.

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
        if not any(frame.due(kind) for frame in waiting):
            return None
        opening = _Opening()
        try:
            self._begin(opening, waiting, kind)
        except BaseException as exc:
            self._abandon(opening, exc)
            raise
        return opening

    def _begin(
        self, opening: _Opening, waiting: list[_Frame], kind: StatementKind
    ) -> None:
        """Open the outermost waiting frame as the transaction the others move into.

        The first of those takes a savepoint at once, and a write takes one for each.
        """
        for frame in waiting:
            enters = not opening.moved or kind is StatementKind.WRITE
            if opening.entered:
                frame.inside = True
                opening.moved.append(frame)
            if enters:
                opening.entered.append(frame)
                self._enter(frame)
                if frame.opened is not None:
                    frame.opened()

    def _enter(self, frame: _Frame) -> None:
        """Enter the waiting frame's block, unless a foreign one opened inside it.

        A block above it would leave first and take its savepoint, so it never enters.
        """
        if frame.inside and not self._clear(frame):
            frame.acted = frame.broken = True
        else:
            self._open(frame)
        self.pending -= 1

    def _open(self, frame: _Frame) -> None:
        """Enter the frame's atomic block, a transaction or a savepoint in one."""
        block = InheritingAtomic(self.connection)
        block.__enter__()
        frame.block = block
        frame.acted = True

    def _clear(self, frame: _Frame) -> bool:
        """Whether each block opened since `frame` was pushed is one a frame holds."""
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
        """Whether `frame` waits for a write inside a transaction."""
        return frame.inside and not frame.acted

    def _abandon(self, opening: _Opening, exc: BaseException) -> None:
        """Roll back a transaction whose first statement failed, as autocommit would.

        The frames that acted for it exit innermost first, then wait for a statement.
        """
        try:
            with ExitStack() as stack:
                for frame in opening.entered:
                    if frame.block is not None:
                        stack.callback(
                            frame.block.__exit__, type(exc), exc, exc.__traceback__
                        )
        finally:
            for frame in opening.entered:
                if frame.acted:
                    frame.acted = frame.broken = False
                    frame.block = None
                    self.pending += 1
            for frame in opening.moved:
                frame.inside = False

    def settle(self, frame: _Frame, *, failed: bool) -> None:
        """Keep or undo what the frame did here, then stop watching it.

        Blocks leave innermost first, so a kept one waits for each savepoint taken after
        its own. A component drawn around a page boundary holds one, as it opens after
        the level of the page and closes later. An error caught by then dooms that one,
        unless a block of the project is open inside it and takes the error itself.
        """
        around = self.frames[self.frames.index(frame) + 1 :]
        try:
            if frame.holds and not failed:
                inside = [other for other in around if other.holds]
                blocks = self.connection.atomic_blocks
                if inside and self._doomed() and blocks[-1] is inside[-1].block:
                    self._lose(inside.pop())
                if inside:
                    frame.kept = True
                    return
            self._close(frame, around, failed=failed)
        finally:
            inner = next((held for held in reversed(self.frames) if held.holds), None)
            if inner is not None and inner.kept:
                self.settle(inner, failed=False)

    def _close(self, frame: _Frame, around: list[_Frame], *, failed: bool) -> None:
        """Leave the block of `frame`, the subtrees `around` it going on without it.

        A rollback that leaves the transaction doomed did not hold, the subtree broke. A
        block kept while it is doomed rolls back all the same, so its work is lost.
        """
        doomed = self._doomed()
        if self._lazy(frame) and doomed:
            frame.broken = True
        block = frame.block
        try:
            if block is not None:
                if failed:
                    self._unwind(around)
                elif doomed and frame.lost is not None:
                    frame.lost()
                block.__exit__(Exception if failed else None, None, None)
                frame.broken = frame.broken or (failed and self._doomed())
        finally:
            self.frames.remove(frame)
            if not frame.acted:
                self.pending -= 1
        if around:
            self._outlive([other for other in around if other in self.frames])

    def _unwind(self, around: list[_Frame]) -> None:
        """Undo the blocks subtrees opened after a failed one took, so they wait again.

        One that is kept already goes for good.
        """
        for frame in reversed(around):
            self._lose(frame)
            if frame.kept:
                self.frames.remove(frame)
                self.pending -= 1

    def _lose(self, frame: _Frame) -> None:
        """Undo the block of an open subtree, which then waits for a statement again."""
        block, frame.block = frame.block, None
        if block is not None:
            block.__exit__(Exception, None, None)
            if frame.lost is not None:
                frame.lost()
        frame.broken = False
        if frame.acted:
            frame.acted = False
            self.pending += 1

    def _outlive(self, around: list[_Frame]) -> None:
        """Let the first subtree left open hold a savepoint once none around it does."""
        connection = self.connection
        depth = len(connection.atomic_blocks)
        for frame in around:
            frame.depth = min(frame.depth, depth)
        waiting = next((frame for frame in around if self._lazy(frame)), None)
        if (
            waiting is not None
            and connection.in_atomic_block
            and not self._doomed()
            and not any(frame.nests for frame in self.frames)
        ):
            self._hold(waiting)
            self.pending -= 1

    def _doomed(self) -> bool:
        connection = self.connection
        return connection.in_atomic_block and transaction.get_rollback(
            using=connection.alias
        )


def _settled(
    guard: _Guard,
    frame: _Frame,
    exc_type: type[BaseException] | None,
    *_details: object,
    failed: bool,
) -> bool:
    """Settle one frame, as failed once a frame settled before it raised."""
    guard.settle(frame, failed=failed or exc_type is not None)
    return False


class _Watch:
    """The frames one handle pushed, one per connection it covers.

    A subtree outside a transaction still nests in a transaction to come.
    """

    __slots__ = ("entries", "lost", "opened", "opens")

    def __init__(
        self,
        opens: StatementKind | None = None,
        opened: Callable[[], None] | None = None,
        lost: Callable[[], None] | None = None,
    ) -> None:
        """Start covering no connection."""
        self.opens = opens
        self.opened = opened
        self.lost = lost
        self.entries: dict[BaseDatabaseWrapper, tuple[_Guard, _Frame]] = {}

    def cover(self, session: "_Session", connection: BaseDatabaseWrapper) -> None:
        """Push a frame for `connection` unless the subtree needs none there."""
        inside = connection.in_atomic_block
        if not inside and self.opens is None and not session.awaits(connection):
            return
        guard = session.guard(connection)
        depth = len(connection.atomic_blocks)
        frame = _Frame(
            depth, inside=inside, opens=self.opens, opened=self.opened, lost=self.lost
        )
        guard.push(frame)
        self.entries[connection] = (guard, frame)

    @property
    def broken(self) -> bool:
        """Whether a transaction the subtree cannot roll back failed under it."""
        return any(frame.broken for _guard, frame in self.entries.values())

    @property
    def held(self) -> bool:
        """Whether a frame of the handle holds its block."""
        return any(frame.holds for _guard, frame in self.entries.values())

    def settle(self, *, failed: bool) -> None:
        """Keep or undo the work on each connection, the last one first.

        A connection whose settle raises leaves every one after it to undo its work.
        """
        entries = tuple(self.entries.values())
        if len(entries) == 1:
            guard, frame = entries[0]
            guard.settle(frame, failed=failed)
            return
        with ExitStack() as stack:
            for guard, frame in entries:
                stack.push(partial(_settled, guard, frame, failed=failed))


class _Session:
    """The guards one thread carries while any lazy savepoint is open on it.

    Nested handles share it, so the wrappers go on and off once per outermost handle.
    """

    __slots__ = ("guards", "stack", "watches")

    def __init__(self) -> None:
        """Start with no guard installed."""
        self.guards: dict[BaseDatabaseWrapper, _Guard] = {}
        self.watches: list[_Watch] = []
        self.stack = ExitStack()

    def guard(self, connection: BaseDatabaseWrapper) -> _Guard:
        """Return the guard of `connection`, installing it on first use."""
        guard = self.guards.get(connection)
        if guard is None:
            guard = self.guards[connection] = _Guard(connection)
            self.stack.enter_context(wrapping(connection, guard))
        return guard

    def awaits(self, connection: BaseDatabaseWrapper) -> bool:
        """Whether a transaction to come waits on `connection` in autocommit."""
        guard = self.guards.get(connection)
        return guard is not None and guard.awaits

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


def awaits_transaction(connection: BaseDatabaseWrapper) -> bool:
    """Whether a transaction to come on this thread waits on `connection` to open."""
    session = _local.get().session
    return session is not None and session.awaits(connection)


@contextmanager
def unwatched(connection: BaseDatabaseWrapper) -> Generator[None]:
    """Run the statements of the block past the guard of `connection`.

    The framework's own statements, as a deadline a job carries, open nothing.
    """
    session = _local.get().session
    guard = None if session is None else session.guards.get(connection)
    if guard is None or guard.busy:
        yield
        return
    guard.busy = True
    try:
        yield
    finally:
        guard.busy = False


class LazySavepoint:
    """Protect one subtree, nested in the transaction around it as `atomic` nests.

    It opens no transaction, it takes a savepoint in one open or to come on `aliases`.
    """

    __slots__ = ("_aliases", "_closed", "_lost", "_session", "_thread", "_watch")

    _session: _Session

    def __init__(
        self, aliases: Iterable[str], lost: Callable[[], None] | None = None
    ) -> None:
        """Hold the aliases in or awaiting a transaction the subtree nests in.

        `lost` runs as a database error the subtree caught takes its writes back.
        """
        self._lost = lost
        self._aliases = tuple(dict.fromkeys(aliases))
        self._watch = self._watching()
        self._closed = False
        self._thread = 0

    def __enter__(self) -> Self:
        """Watch the given aliases."""
        self._thread = threading.get_ident()
        local = _local.get()
        session = local.session
        if session is None:
            session = local.session = _Session()
        self._session = session
        session.watches.append(self._watch)
        try:
            for alias in self._aliases:
                self._watch.cover(session, connections[alias])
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

    def _watching(self) -> _Watch:
        return _Watch(lost=self._lost)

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
    """Run in a transaction on each alias, opened before the first statement of `first`.

    Statements before it run in autocommit, so a view that writes nothing opens nothing.
    `opened` runs inside each transaction as it opens, ahead of the statement.
    """

    __slots__ = ("_first", "_opened")

    def __init__(
        self,
        aliases: Iterable[str],
        *,
        first: StatementKind = StatementKind.WRITE,
        opened: Callable[[], None] | None = None,
    ) -> None:
        """Hold the aliases, the first one settling first as nested blocks settle."""
        self._first = first
        self._opened = opened
        super().__init__(tuple(aliases)[::-1])

    @property
    def held(self) -> bool:
        """Whether a transaction of the handle is open."""
        return self._watch.held

    @override
    def _watching(self) -> _Watch:
        return _Watch(self._first, self._opened)


__all__ = [
    "WRITES",
    "AtomicMode",
    "LazyAtomic",
    "LazySavepoint",
    "awaits_transaction",
    "keep_savepoints",
    "on_commit",
    "unwatched",
]
