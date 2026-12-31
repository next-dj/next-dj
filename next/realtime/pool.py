"""The bounded realtime thread pools, apart from the shared one so none starves it."""

import asyncio
import atexit
import functools
import inspect
from collections import deque
from collections.abc import Callable
from concurrent.futures import Executor, Future
from contextlib import suppress
from contextvars import ContextVar, Token
from types import TracebackType
from typing import Any, Final, Self, override

from django.dispatch import Signal

from next.bridge.hops import hop_on
from next.bridge.workers import WorkerPool, Workers, shared_pool
from next.caches import FORK, FRAMEWORK, lock

from .limits import PoolLimits


type _Responses = list[tuple[Callable[..., object], object]]


def _worker_size() -> int:
    """Read the size `REALTIME['WORKER_POOL']` names now."""
    return PoolLimits.workers().size


CALL_PATIENCE: Final = 5.0
"""The seconds a call holds its slot, and the least a recheck waits for its answer."""

worker_pool = WorkerPool("next-worker", _worker_size, CALL_PATIENCE)
"""The bulkhead that handshakes, access rechecks and transforms run in.

A slow session store or transform then queues only these threads, not the shared ones.
"""

FORK.attach(worker_pool.forget)
FRAMEWORK.attach(worker_pool.reset)
atexit.register(worker_pool.reset)


class ThreadShare:
    """The handler threads one connection holds now, at most `limit`, and its queue.

    The pool's lock guards `busy`, `waiting` and `queued`, so any thread may move them.
    """

    __slots__ = ("busy", "limit", "queued", "waiting")

    def __init__(self, limit: int) -> None:
        """Start with no thread held and nothing waiting."""
        self.limit = limit
        self.busy = 0
        self.queued = False
        self.waiting: deque[_Waiter] = deque()


class _Waiter:
    """One claim waiting for a thread, resolved on the loop it waits on."""

    __slots__ = ("future", "granted", "loop", "share")

    def __init__(self, loop: asyncio.AbstractEventLoop, share: ThreadShare) -> None:
        self.loop = loop
        self.share = share
        self.future: asyncio.Future[None] = loop.create_future()
        self.granted = False


_LEASE: ContextVar["Lease | None"] = ContextVar("next_realtime_lease", default=None)


class Lease:
    """One event's hold on its connection slot, kept until its pool threads return.

    `release` runs once on the event loop, after the `with` block and the last thread.
    """

    __slots__ = ("_closed", "_release", "_threads", "_token", "share")
    _token: Token["Lease | None"]

    def __init__(self, share: ThreadShare, release: Callable[[], None]) -> None:
        """Bind the lease to its connection's share and the slot it frees."""
        self.share = share
        self._release: Callable[[], None] | None = release
        self._threads = 0
        self._closed = False

    def __enter__(self) -> Self:
        """Make the lease the one sync handlers of this task claim threads under."""
        self._token = _LEASE.set(self)
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """End the event, freeing the slot now unless a thread still runs."""
        _LEASE.reset(self._token)
        self._closed = True
        self._settle()

    def take(self) -> None:
        """Count one more thread of the event, on the event loop."""
        self._threads += 1

    def give(self) -> None:
        """Count a thread of the event as returned, on the event loop."""
        self._threads -= 1
        self._settle()

    def _settle(self) -> None:
        release = self._release
        if self._closed and not self._threads and release is not None:
            self._release = None
            release()


class PoolThread:
    """A claimed handler pool thread, given back once its call ends or never runs."""

    __slots__ = ("_lease", "_pool", "_share")

    def __init__(
        self, pool: "HandlerPool", share: ThreadShare, lease: Lease | None
    ) -> None:
        """Hold a granted thread, the share it counts against and the event it runs."""
        self._pool = pool
        self._share = share
        self._lease = lease
        if lease is not None:
            lease.take()

    def give(self) -> None:
        """Return a thread no handler ran on, on the event loop."""
        self._pool.release(self._share)
        if self._lease is not None:
            self._lease.give()

    async def run[T](self, handler: Callable[[T], object], event: T) -> None:
        """Run a sync handler on the thread, a cancel leaving it to finish alone.

        A sync-looking handler that returns an awaitable is awaited, so `ok` means done.
        """
        returned = functools.partial(self._returned, asyncio.get_running_loop())
        executor = _Returning(self._pool.executor, returned)
        outcome = await hop_on(functools.partial(handler, event), executor)()
        if inspect.isawaitable(outcome):
            await outcome

    def _returned(self, loop: asyncio.AbstractEventLoop) -> None:
        """Give the thread back from wherever its call ended, the lease on `loop`.

        The lease goes first, so no event after the release is refused over it.
        """
        if self._lease is not None:
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(self._lease.give)
        self._pool.release(self._share)


class _Returning(Executor):
    """Submit to `executor` and call `returned` once the call ends or never runs.

    A done callback runs on every end, a call cancelled while still queued included.
    """

    def __init__(self, executor: Executor, returned: Callable[[], None]) -> None:
        """Queue onto `executor`, calling `returned` once per submitted call."""
        self._executor = executor
        self._returned = returned

    @override
    def submit[**P, R](
        self, fn: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
    ) -> Future[R]:
        """Queue the call, calling `returned` at once if the executor refuses it."""
        try:
            future = self._executor.submit(fn, *args, **kwargs)
        except RuntimeError:
            self._returned()
            raise
        future.add_done_callback(self._ended)
        return future

    def _ended(self, _future: Future[Any]) -> None:
        self._returned()


class HandlerPool:
    """The bulkhead sync upstream handlers run in, shared fairly between connections.

    A claim waits its turn, freed threads going round-robin to connections under share.
    """

    __slots__ = ("__weakref__", "_busy", "_executor", "_limits", "_lock", "_ready")

    def __init__(self) -> None:
        """Start unsized, `REALTIME['HANDLER_POOL']` read on first use."""
        self._lock = lock()
        self._limits: PoolLimits | None = None
        self._executor: Workers | None = None
        self._busy = 0
        self._ready: deque[ThreadShare] = deque()

    @property
    def limits(self) -> PoolLimits:
        """Return the pool size and the share of one connection."""
        with self._lock:
            return self._sized()

    @property
    def busy(self) -> int:
        """Return how many threads handlers hold now, a timed-out one's included."""
        return self._busy

    @property
    def executor(self) -> Executor:
        """Return the pool's threads, started on first use."""
        with self._lock:
            limits = self._sized()
            if self._executor is None:
                self._executor = Workers(limits.size, "next-handler")
            return self._executor

    def _sized(self) -> PoolLimits:
        """Read the limits once, under the lock, granting what a larger size frees."""
        limits = self._limits
        if limits is None:
            limits = self._limits = PoolLimits.handlers()
            self._grant(limits)
        return limits

    def reset(self) -> None:
        """Read the setting again on next use, retiring threads as handlers return."""
        with self._lock:
            executor, self._executor = self._executor, None
            self._limits = None
        if executor is not None:
            executor.shutdown()

    def forget(self) -> None:
        """Start over in a forked child, whose parent's threads and lock never ran."""
        self._lock = lock()
        self._executor = None
        self._limits = None
        self._busy = 0
        self._ready = deque()

    def share(self) -> ThreadShare:
        """Return a fresh connection's share of the threads."""
        return ThreadShare(self.limits.share)

    async def claim(self) -> PoolThread:
        """Take a thread under the current lease, waiting fairly while none is free."""
        lease = _LEASE.get()
        share = self.share() if lease is None else lease.share
        with self._lock:
            size = self._sized().size
            if self._busy < size and share.busy < share.limit and not share.waiting:
                self._busy += 1
                share.busy += 1
                return PoolThread(self, share, lease)
            waiter = _Waiter(asyncio.get_running_loop(), share)
            share.waiting.append(waiter)
            self._enqueue(share)
        try:
            await waiter.future
        except asyncio.CancelledError:
            self._withdraw(waiter)
            raise
        return PoolThread(self, share, lease)

    def _withdraw(self, waiter: _Waiter) -> None:
        """Drop a cancelled claim, passing on a thread it was granted meanwhile."""
        with self._lock:
            if not waiter.granted:
                waiter.share.waiting.remove(waiter)
                return
        if not waiter.future.cancelled():
            self.release(waiter.share)

    def _enqueue(self, share: ThreadShare) -> None:
        """Queue a share for the next freed thread, once, while under its limit."""
        if share.waiting and share.busy < share.limit and not share.queued:
            share.queued = True
            self._ready.append(share)

    def release(self, share: ThreadShare) -> None:
        """Return a thread from any thread, handing it to the next share in turn."""
        with self._lock:
            self._busy -= 1
            share.busy -= 1
            self._enqueue(share)
            if self._limits is not None:
                self._grant(self._limits)

    def _grant(self, limits: PoolLimits) -> None:
        """Hand every free thread to the queued claims in turn, under the lock."""
        while self._busy < limits.size and (waiter := self._next()) is not None:
            try:
                waiter.loop.call_soon_threadsafe(self._hand, waiter)
            except RuntimeError:
                self._busy -= 1
                waiter.share.busy -= 1

    def _next(self) -> _Waiter | None:
        """Grant the first waiter of the next queued share, under the lock."""
        while self._ready:
            share = self._ready.popleft()
            share.queued = False
            if not share.waiting or share.busy >= share.limit:
                continue
            waiter = share.waiting.popleft()
            waiter.granted = True
            self._busy += 1
            share.busy += 1
            self._enqueue(share)
            return waiter
        return None

    def _hand(self, waiter: _Waiter) -> None:
        """Wake a granted waiter on its loop, or pass the thread on once it left."""
        if waiter.future.done():
            self.release(waiter.share)
        else:
            waiter.future.set_result(None)


handler_pool = HandlerPool()
FORK.attach(handler_pool.forget)
FRAMEWORK.attach(handler_pool.reset)
atexit.register(handler_pool.reset)


class PooledSignal(Signal):
    """A signal whose async send runs its receivers off the loop, on the shared pool.

    Django's `send_robust` runs on a pool thread and hands async receivers back.
    """

    @override
    async def asend_robust(self, sender: object, **named: object) -> _Responses:
        """Send off the loop, nothing at all while no receiver listens to `sender`."""
        if not self.has_listeners(sender):
            return []
        return await shared_pool.run(self.send_robust, sender, **named)


__all__ = [
    "CALL_PATIENCE",
    "HandlerPool",
    "Lease",
    "PoolThread",
    "PooledSignal",
    "ThreadShare",
    "handler_pool",
    "worker_pool",
]
