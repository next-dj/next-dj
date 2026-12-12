"""The driver of one response on the server loop, every wait an await."""

import asyncio
import contextvars
import threading
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Coroutine, Iterable
from contextlib import suppress
from functools import partial
from typing import TYPE_CHECKING, Any, cast, override

from asgiref.sync import sync_to_async
from django.dispatch import Signal

from next.bridge.hops import Handoff
from next.bridge.tasks import StealableTask
from next.conf.defer import defer_seconds
from next.defer.coordinator import runner
from next.defer.coordinator.machine import Emit, Machine, Unit
from next.defer.coordinator.orphans import orphans
from next.defer.executors.hygiene import refresh_connections
from next.defer.ledger import ResponseJobs
from next.defer.markers import Lane, ServerKind
from next.defer.signals import boundary_jobs_cut, boundary_jobs_hung
from next.deps.loader import drain_loaders
from next.transactions.connections import close_connections

from .base import (
    CHECK,
    COALESCE,
    FAILED,
    TICK,
    Closed,
    Driver,
    Message,
    Owner,
    Refused,
    Run,
    error_of,
    logger,
)
from .permits import RequestPermits, request_permits


if TYPE_CHECKING:
    from next.ports import Timer


async def _outlast(tasks: Iterable[asyncio.Future[Any]]) -> bool:
    """Wait until all of `tasks` are done, saying whether a cancel came meanwhile."""
    pending = {task for task in tasks if not task.done()}
    cancelled = False
    while pending:
        try:
            await asyncio.wait(pending)
        except asyncio.CancelledError:
            cancelled = True
        pending = {task for task in pending if not task.done()}
    return cancelled


class AsyncDriver(Driver):
    """Drive one response on the server loop, inside the async body iterator.

    A hop still running a job as the response ends goes to the orphans, never awaited.
    """

    _loop: asyncio.AbstractEventLoop
    _permits: RequestPermits

    def __init__(self, owner: Owner, session: ResponseJobs) -> None:
        """Hold no loop until the first batch is asked for."""
        super().__init__(owner, session, ServerKind.ASGI)
        self._queue: asyncio.Queue[Message] = asyncio.Queue()
        self._loop_thread: int | None = None
        self._timer: Timer | None = None
        self._wake_at = float("-inf")
        self._batches: set[asyncio.Task[None]] = set()
        self._hopping: dict[asyncio.Task[None], tuple[Run, ...]] = {}
        self._orphaned = False
        self._dispatched: set[asyncio.Task[None]] = set()
        self._lane: Handoff | None = None
        self._queued: deque[Run] = deque()
        self._queue_timeout = defer_seconds("EXECUTOR", "QUEUE_TIMEOUT")

    async def run(self) -> AsyncGenerator[Emit, None]:
        """Yield the batches, each request for the next one acknowledging the last.

        The last batch of a cut still comes after the finish.
        """
        self._loop = asyncio.get_running_loop()
        self._loop_thread = threading.get_ident()
        try:
            self._permits = request_permits()
            self._open()
            while self._emits or self._finish is None:
                if self._emits:
                    emit = self._emits.popleft()
                    try:
                        yield emit
                    except BaseException:
                        self._consumer = True
                        raise
                    self._acknowledge()
                elif not self._collect():
                    await self._next_event()
        except Exception:
            if self._consumer:
                raise
            self._logged = True
            logger.exception(FAILED)
        finally:
            self._close()
            await self._join()

    async def _join(self) -> None:
        """Wait for the hops and the sync batch calls to end, cancelled or not.

        A hop still running a job is handed to the orphans and announced instead.
        """
        hung = {hop: runs for hop, runs in self._hopping.items() if _busy(runs)}
        rest = [hop for hop in self._hopping if hop not in hung]
        if hung:
            await self._orphan(hung)
        cut = self._cut(len(hung))
        if cut is not None:
            await _announce(boundary_jobs_cut, cut)
        cancelled = await _outlast(rest)
        scope = self._runtime.scope if self._opened else None
        while scope is not None:
            calls = drain_loaders(scope)
            if not calls:
                break
            cancelled = await _outlast(calls) or cancelled
        if cancelled:
            raise asyncio.CancelledError

    async def _orphan(self, hung: dict[asyncio.Task[None], tuple[Run, ...]]) -> None:
        """Hand the hops still running a job to the orphans, so no response waits."""
        self._orphaned = True
        held = 0
        for hop in hung:
            held = orphans.adopt(hop)
        if boundary_jobs_hung.has_listeners(Machine):
            jobs = tuple(
                task.job.id
                for runs in hung.values()
                for run in runs
                if run.busy
                for task in run.unit.tasks
                if task.job.id not in run.reported
            )
            announced = {
                "response_id": self._session.response_id,
                "jobs": jobs,
                "hung": held,
            }
            await _announce(boundary_jobs_hung, announced)

    def _collect(self) -> bool:
        received = False
        while not self._queue.empty():
            received = True
            self._receive(self._queue.get_nowait())
        return received

    async def _next_event(self) -> None:
        capacity = self._executor.capacity()
        self._take(self._machine.capacity(capacity, self._clock.now()))
        if self._emits or self._finish is not None:
            return
        check = self._steal_overdue()
        if check is None:
            self._receive(await self._queue.get())
            return
        timer = self._clock.call_at(self._loop, check, self._post, CHECK)
        try:
            message = await self._queue.get()
        finally:
            timer.cancel()
        self._receive(message)

    def _steal_overdue(self) -> float | None:
        """Take own pool units queued past `QUEUE_TIMEOUT` onto the request thread.

        Each needs a free request permit, asked for again a `QUEUE_TIMEOUT` later
        when none is free. It returns the instant of the next check, `None` for none.
        """
        now = self._clock.now()
        timeout = self._queue_timeout
        queued = self._queued
        checks: list[float] = []
        for _ in range(len(queued)):
            run = queued.popleft()
            work = cast("StealableTask[None]", run.work)
            if run.abandoned or work.future.running() or work.future.done():
                continue
            due = run.queued + timeout
            if now < due:
                checks.append(due)
            elif self._permits.take():
                stealing = self._hop_task(self._steal_hop(run, work))
                stealing.add_done_callback(self._unpermit)
                continue
            else:
                checks.append(now + max(timeout, COALESCE))
            queued.append(run)
        return min(checks, default=None)

    async def _steal_hop(self, run: Run, work: StealableTask[None]) -> None:
        """Run a queued pool unit on the request thread under a taken permit."""
        steal = sync_to_async(
            self._steal_here, thread_sensitive=True, context=self._restored()
        )
        await self._hopped(steal(work), (run,))

    def _restored(self) -> contextvars.Context:
        """Return a copy of the snapshot, which a hop restores on the request thread."""
        return self._runtime.snapshot.context.copy()

    def _keep(self) -> None:
        """Keep the snapshot the hop restored here, so its jobs need no hop."""
        snapshot = self._runtime.snapshot
        if snapshot.get() is None:
            snapshot.keep(contextvars.copy_context())

    def _unpermit(self, _task: asyncio.Task[None]) -> None:
        self._permits.release()

    def _steal_here(self, work: StealableTask[None]) -> None:
        self._request_thread = threading.get_ident()
        self._keep()
        try:
            self._executor.steal(work)
        finally:
            self._settle()

    def _settle(self) -> None:
        """Check the connections a hop the orphans took left, as no request ends it."""
        if self._orphaned:
            refresh_connections()

    def _hop_task(self, hop: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        batch = self._loop.create_task(hop)
        self._batches.add(batch)
        batch.add_done_callback(self._batches.discard)
        return batch

    async def _hopped(self, hop: Awaitable[None], runs: tuple[Run, ...]) -> None:
        """Await a hop to the request thread running `runs`, marked while it runs."""
        current = cast("asyncio.Task[None]", asyncio.current_task())
        self._hopping[current] = runs
        try:
            await hop
        finally:
            self._hopping.pop(current, None)

    @override
    def _dispatch(self, run: Run) -> StealableTask[None]:
        """Queue the unit through asgiref, which restores the snapshot on its thread.

        The hop starts at once, so the executor takes or refuses the unit right here.
        """
        lane = self._lane
        if lane is None:
            lane = self._lane = Handoff(self._executor.submit)
        task, work = lane.start(
            partial(self._landed_body, run), self._restored(), self._loop
        )
        self._dispatched.add(task)
        task.add_done_callback(self._dispatched.discard)
        task.add_done_callback(partial(self._pool_done, run))
        return work

    def _landed_body(self, run: Run) -> None:
        """Keep the snapshot asgiref restored on this thread, then run the unit."""
        self._keep()
        self._pool_body(run)

    @override
    def _post(self, message: Message) -> None:
        if threading.get_ident() == self._loop_thread:
            self._queue.put_nowait(message)
            return
        with suppress(RuntimeError):
            self._loop.call_soon_threadsafe(self._queue.put_nowait, message)

    @override
    def _watch(self, run: Run, work: StealableTask[None]) -> None:
        self._queued.append(run)

    def _pool_done(self, run: Run, future: asyncio.Future[None]) -> None:
        self._post(Closed(run, error_of(future)))

    @override
    def _request(self, units: tuple[Unit, ...]) -> None:
        runs = [self._register(unit, Lane.REQUEST) for unit in units]
        self._hop_task(self._request_lane(runs))

    async def _request_lane(self, runs: list[Run]) -> None:
        """Run request-lane units in one hop under a permit, refusing chosen ones."""
        permits = self._permits
        if not permits.take():
            runs = self._refuse_unforced(runs)
            if not runs:
                return
            until = max(run.counted.until for run in runs)
            if not await permits.wait(until):
                self._expire(runs)
                return
        hop = sync_to_async(self._hop, thread_sensitive=True, context=self._restored())
        try:
            await self._hopped(hop(runs), tuple(runs))
        finally:
            permits.release()

    def _refuse_unforced(self, runs: list[Run]) -> list[Run]:
        """Send the units no rule forced back to the pool, keeping the forced ones."""
        forced: list[Run] = []
        for run in runs:
            if run.unit.placement.forced:
                forced.append(run)
            else:
                self._shut(run)
                self._post(Refused(run.unit.id))
        return forced

    def _expire(self, runs: list[Run]) -> None:
        for run in runs:
            unit = run.unit
            for task in unit.tasks:
                self._post(runner.skipped(unit.id, task, unit.placement))
            self._post(Closed(run, None))

    def _hop(self, runs: list[Run]) -> None:
        """Run request-lane units in order on the request thread, each counted alone.

        A unit counts only once it starts, as the units behind it wait for its end.
        """
        self._request_thread = threading.get_ident()
        self._keep()
        try:
            for run in runs:
                with run.counted:
                    self._run_hopped(run)
                self._post(Closed(run, None))
        finally:
            self._settle()

    def _run_hopped(self, run: Run) -> None:
        """Run the jobs of one request-lane unit until it is abandoned."""
        unit = run.unit
        for task in unit.tasks:
            if not run.begin():
                return
            try:
                report = runner.run(
                    self._runtime,
                    unit.id,
                    task,
                    unit.placement,
                    lane=Lane.REQUEST,
                    queued=run.queued,
                    count=run.counted.job,
                )
            finally:
                run.done()
            self._post(report)

    @override
    def _wake(self, at: float) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._wake_at = at
        self._timer = self._clock.call_at(self._loop, at, self._post, TICK)

    @override
    def _tick(self) -> None:
        """Tick past the wake instant, arming again a timer the loop ran early."""
        if self._clock.now() < self._wake_at:
            self._wake(self._wake_at)
            return
        super()._tick()

    @override
    def _release(self) -> None:
        """Cancel the timer and every request task not yet running on the thread."""
        if self._timer is not None:
            self._timer.cancel()
        self._queued.clear()
        for batch in tuple(self._batches):
            if batch not in self._hopping:
                batch.cancel()


async def _announce(signal: Signal, announced: dict[str, object]) -> None:
    """Send `signal` from a worker thread, as a hung job may hold the request thread."""
    await asyncio.to_thread(_send, signal, announced)


def _send(signal: Signal, announced: dict[str, object]) -> None:
    """Send `signal` to its receivers, then close the connections they opened here.

    The worker thread outlives the send, so no connection of a receiver is left on it.
    """
    try:
        signal.send_robust(sender=Machine, **announced)
    finally:
        close_connections()


def _busy(runs: tuple[Run, ...]) -> bool:
    """Whether a job of `runs` still runs, which nothing can stop."""
    return any(run.busy for run in runs)


__all__ = ["AsyncDriver"]
