"""Replay captured state around a job on a pool thread and carry its deadline."""

import math
from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from typing import Final, Protocol, cast

from django.db import connections, transaction
from django.db.backends.base.base import BaseDatabaseWrapper

from next.connections import wrapping
from next.defer.executors import retire_thread
from next.defer.markers import Captured
from next.ports import current_clock
from next.transactions.savepoints import LazyAtomic, awaits_transaction, unwatched
from next.transactions.statements import (
    SavepointAction,
    StatementKind,
    savepoint_action,
    statement_kind,
)
from next.transactions.status import transaction_open

from .backends import ConnectionState, ThreadState
from .carriers import DeadlineCarrier, deadline_carriers


type _Entries = list[tuple[ConnectionState, object]]

TIMEOUT_FLOOR: Final = 0.05
"""The least timeout in seconds a job deadline sends to the database."""


def timeout_ms(remaining: float, floor: float) -> int:
    """Return `remaining` seconds in whole milliseconds rounded up, at least `floor`."""
    return max(math.ceil(remaining * 1000), math.ceil(floor * 1000))


class Replayable(Protocol):
    """What a job replays, a `ResponseJobs` or the `States` a capture returned."""

    @property
    def threads(self) -> tuple[Captured, ...]:
        """Return the captured thread states in backend order."""

    @property
    def connections(self) -> tuple[Captured, ...]:
        """Return the captured connection states, each naming its alias."""


class _Replay:
    """The execute wrapper of one alias for the length of a job.

    It carries the deadline before the job's first data statement and replays the state
    in a transaction of its own, or in the job's open one for as long as that one lasts.
    The transaction of its own is a lazy one, so the job's boundaries nest inside it.
    """

    __slots__ = (
        "armed",
        "borrowed",
        "busy",
        "carrier",
        "connection",
        "deadline",
        "driver",
        "lapsed",
        "opened",
        "states",
        "token",
        "transaction",
    )

    def __init__(
        self,
        connection: BaseDatabaseWrapper,
        states: _Entries,
        carrier: DeadlineCarrier | None,
        deadline: float,
    ) -> None:
        """Hold the states and the carrier, applying nothing yet."""
        self.connection = connection
        self.states = tuple(states)
        self.carrier = carrier
        self.deadline = deadline
        self.transaction = (
            LazyAtomic(
                (connection.alias,), first=StatementKind.READ, opened=self.replayed
            )
            if states
            else None
        )
        self.busy = False
        self.driver: object = None
        self.token: object = None
        self.armed = False
        self.borrowed = False
        self.lapsed = False
        self.opened: list[str] = []

    def __call__(
        self, execute: Callable[..., object], sql: object, *rest: object
    ) -> object:
        """Carry the deadline and replay the state before a data statement needs it."""
        if self.busy or self._holding():
            return execute(sql, *rest)
        tied = self.armed or self.borrowed
        if tied and not self._open():
            self.lapsed = True
        kind = statement_kind(sql)
        if kind < StatementKind.READ:
            if tied:
                self._watch(sql, kind)
            return execute(sql, *rest)
        self.busy = True
        try:
            acted = self._arm()
            if self.states and self._borrow():
                acted = True
            if acted:
                self.lapsed = False
                self.opened = []
        finally:
            self.busy = False
        return execute(sql, *rest)

    def _holding(self) -> bool:
        """Whether the state transaction of its own is open."""
        held = self.transaction
        return held is not None and held.held

    def _open(self) -> bool:
        """Whether a transaction of the job still runs, an unknown one counted ended."""
        connection = self.connection
        return connection.in_atomic_block and transaction_open(connection) is True

    def _watch(self, sql: object, kind: StatementKind) -> None:
        """Mark what the wrapper set in the job's transaction lapsed once undone.

        A rollback keeps it only to a savepoint opened after the wrapper acted.
        """
        found = savepoint_action(sql)
        if found is None:
            self.lapsed = self.lapsed or kind is StatementKind.CONTROL
            return
        action, name = found
        opened = self.opened
        if action is SavepointAction.OPEN:
            opened.append(name)
        elif name in opened:
            kept = action is SavepointAction.ROLLBACK
            del opened[opened.index(name) + kept :]
        elif action is SavepointAction.ROLLBACK:
            self.lapsed = True

    def _remaining(self) -> int:
        return timeout_ms(self.deadline - current_clock().now(), TIMEOUT_FLOOR)

    def _doomed(self) -> bool:
        """Whether the job's block waits for a rollback, so no statement reaches it."""
        connection = self.connection
        return connection.in_atomic_block and transaction.get_rollback(
            using=connection.alias
        )

    def _arm(self) -> bool:
        """Carry the deadline once per driver connection, again once its block lapsed.

        It returns whether it set the deadline inside a transaction the job opened.
        """
        carrier = self.carrier
        connection = self.connection
        driver = connection.connection
        fresh = driver is not self.driver
        if carrier is None or not (fresh or (self.armed and self.lapsed)):
            return False
        if self._doomed():
            return False
        with unwatched(connection):
            token = carrier.arm(connection, self._remaining())
        if fresh:
            self.driver = driver
            self.token = token
        self.armed = connection.in_atomic_block
        return self.armed

    def _borrow(self) -> bool:
        """Replay in the job's open block, telling whether it replayed there.

        Outside one the state transaction opens as the statement reaches its guard.
        A doomed block gets nothing, its statement raising before it reaches the server.
        """
        if not self.connection.in_atomic_block:
            return False
        if (self.borrowed and not self.lapsed) or self._doomed():
            return False
        self._replay()
        self.borrowed = True
        return True

    def replayed(self) -> None:
        """Replay the state in the transaction of its own, as it opens.

        A commit hook opens it past the wrapper, so the deadline is carried here too,
        again when a block of the job that ended by now had carried it.
        """
        self.busy = True
        self.lapsed = True
        try:
            self._arm()
            self._replay()
        finally:
            self.busy = False
        self.borrowed = False

    def _replay(self) -> None:
        connection = self.connection
        with unwatched(connection):
            if self.carrier is not None:
                self.carrier.join(connection, self._remaining())
            for backend, state in self.states:
                backend.apply(state, connection)

    def close(self) -> None:
        """Undo what the carrier set as the job ends."""
        self.busy = True
        carrier = self.carrier
        driver = self.driver
        if carrier is not None and driver is not None:
            self._disarm(carrier, driver)

    def _disarm(self, carrier: DeadlineCarrier, driver: object) -> None:
        """Undo what the carrier set, unless the job closed the connection it armed."""
        connection = self.connection
        if driver is connection.connection:
            with unwatched(connection):
                carrier.disarm(connection, self.token)


def _entries(
    captured: tuple[Captured, ...], carrier: DeadlineCarrier
) -> dict[str, _Entries]:
    """Group the captured states by alias, adding each alias a carrier arms alone."""
    entries: dict[str, _Entries] = {}
    for item in captured:
        if item.alias is not None:
            source = cast("ConnectionState", item.source)
            entries.setdefault(item.alias, []).append((source, item.state))
    if carrier.standalone:
        for alias in connections:
            if carrier.reaches(connections[alias]):
                entries.setdefault(alias, [])
    return entries


def _apply_threads(stack: ExitStack, captured: tuple[Captured, ...]) -> None:
    """Apply each thread state, queueing its reset so they unwind in reverse order.

    A state that fails to apply or reset may linger, so the pool retires the thread.
    """
    for item in captured:
        backend = cast("ThreadState", item.source)
        try:
            token = backend.apply(item.state)
        except BaseException:
            retire_thread()
            raise
        stack.callback(_reset, backend, token)


def _reset(backend: ThreadState, token: object) -> None:
    try:
        backend.reset(token)
    except BaseException:
        retire_thread()
        raise


def _wrap(
    stack: ExitStack,
    entries: dict[str, _Entries],
    carrier: DeadlineCarrier,
    deadline: float,
) -> None:
    """Push one wrapper per alias, its connection opened by the first query.

    The state transaction ends first, then the carrier disarms, then the wrapper goes.
    `callproc` and the raw driver skip every execute wrapper, so they get no state.
    """
    for alias, states in entries.items():
        connection = connections[alias]
        reached = carrier if carrier.reaches(connection) else None
        replay = _Replay(connection, states, reached, deadline)
        stack.enter_context(wrapping(connection, replay))
        stack.callback(replay.close)
        if replay.transaction is not None:
            stack.enter_context(replay.transaction)


@contextmanager
def job_guard(states: Replayable, *, deadline: float) -> Generator[None]:
    """Run a pool job with the view's thread state and lazy connection state replayed.

    `deadline` is the job's settle instant, and every replay unwinds on exit.
    """
    carrier = deadline_carriers.get()
    entries = _entries(states.connections, carrier)
    if not states.threads and not entries:
        yield
        return
    with ExitStack() as stack:
        _apply_threads(stack, states.threads)
        _wrap(stack, entries, carrier, deadline)
        yield


@contextmanager
def deadline_guard(*, deadline: float) -> Generator[None]:
    """Hand a request-lane job's deadline to each connection a carrier arms alone.

    A connection in or awaiting a view transaction stays bare, as it outlives the job.
    """
    carrier = deadline_carriers.get()
    entries: dict[str, _Entries] = {}
    if carrier.standalone:
        for alias in connections:
            connection = connections[alias]
            if not carrier.reaches(connection) or connection.in_atomic_block:
                continue
            if not awaits_transaction(connection):
                entries[alias] = []
    if not entries:
        yield
        return
    with ExitStack() as stack:
        _wrap(stack, entries, carrier, deadline)
        yield


__all__ = ["TIMEOUT_FLOOR", "Replayable", "deadline_guard", "job_guard", "timeout_ms"]
