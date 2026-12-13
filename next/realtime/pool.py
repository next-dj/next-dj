"""Blocking work run off the event loop on bounded thread pools, with fresh DB links."""

import asyncio
import atexit
import functools
import inspect
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Executor, Future
from contextlib import suppress
from contextvars import ContextVar, Token
from queue import Empty, SimpleQueue
from types import TracebackType
from typing import Any, Final, Self, override

from asgiref.sync import sync_to_async
from django.db import close_old_connections
from django.dispatch import Signal

from next.bridge.hops import hop_on
from next.bridge.loop import running_loop
from next.bridge.tasks import StealableTask, contextless
from next.caches import FORK, FRAMEWORK, SERIALS, lock
from next.transactions.connections import close_connections

from .limits import CLOSE_TIMEOUT, PoolLimits


logger = logging.getLogger(__name__)

type _Responses = list[tuple[Callable[..., object], object]]

_STOPPED: Final = "The realtime pool was shut down, so it runs no new call."


async def run_detached[**P, R](
    func: Callable[P, R], *args: P.args, **kwargs: P.kwargs
) -> R:
    """Run blocking subscriber code on the shared pool instead of the one sync thread.

    A long-lived socket opens no thread-sensitive context, so such calls serialize.
    """
    call = _fresh_links(func, *args, **kwargs)
    return await sync_to_async(call, thread_sensitive=False)()


async def run_pooled[**P, R](
    executor: Executor, func: Callable[P, R], *args: P.args, **kwargs: P.kwargs
) -> R:
    """Run blocking code on its own pool, so it never queues the shared one."""
    return await hop_on(_fresh_links(func, *args, **kwargs), executor)()


class _Workers(Executor):
    """Threads started on demand up to `size`, each closing its database links on exit.

    Django keeps a connection per thread, so a thread that leaves unclosed leaks it.
    """

    def __init__(self, size: int, name: str) -> None:
        """Start without threads, naming each one after `name`."""
        self._size = size
        self._name = name
        self._queue: SimpleQueue[StealableTask[Any] | None] = SimpleQueue()
        self._idle = threading.Semaphore(0)
        self._lock = lock()
        self._threads: list[threading.Thread] = []
        self._stopped = False

    @override
    def submit[**P, R](
        self, fn: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
    ) -> Future[R]:
        """Queue the call and start a thread for it unless one idles, in no context."""
        task = StealableTask(functools.partial(fn, *args, **kwargs))
        with self._lock:
            if self._stopped:
                raise RuntimeError(_STOPPED)
            self._queue.put(task)
            self._staff()
        return task.future

    def _staff(self) -> None:
        """Start a thread unless one idles or the pool is full, under the lock."""
        if self._idle.acquire(blocking=False) or len(self._threads) >= self._size:
            return
        thread = threading.Thread(
            target=self._serve, name=f"{self._name}-{SERIALS.draw()}", daemon=True
        )
        contextless(thread.start)
        self._threads.append(thread)

    @override
    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        """Refuse new calls and stop each thread once the calls queued before it ran.

        With `wait` it joins them for a bounded time, apart from the thread calling it.
        """
        with self._lock:
            self._stopped = True
            threads = tuple(self._threads)
        if cancel_futures:
            self._cancel_queued()
        for _ in threads:
            self._queue.put(None)
        if wait:
            _join(threads)

    def _cancel_queued(self) -> None:
        """Cancel every call still queued, which its thread then skips."""
        while True:
            try:
                task = self._queue.get_nowait()
            except Empty:
                return
            if task is not None:
                task.future.cancel()

    def _serve(self) -> None:
        """Run queued calls until a stop, then close the thread's connections.

        An interrupt a call raised already fails its future, so the thread serves on.
        """
        while (task := self._queue.get()) is not None:
            try:
                task.run()
            except BaseException:
                logger.exception("A realtime pool call raised an interrupt.")
            del task
            self._idle.release()
        close_connections()


def _join(threads: tuple[threading.Thread, ...]) -> None:
    """Join `threads` up to `CLOSE_TIMEOUT` in all, skipping the calling thread.

    A loop thread joins none, as a pool call hopping back onto its loop would stall it.
    """
    if running_loop() is not None:
        return
    current = threading.current_thread()
    deadline = time.monotonic() + CLOSE_TIMEOUT
    for thread in threads:
        if thread is not current:
            thread.join(max(0.0, deadline - time.monotonic()))


class WorkerPool:
    """The bulkhead that handshakes, access rechecks and transforms run in.

    A slow session store or transform then queues only these threads, not the loop's.
    """

    __slots__ = ("__weakref__", "_executor", "_lock")

    def __init__(self) -> None:
        """Start without threads until the first call."""
        self._lock = lock()
        self._executor: _Workers | None = None

    @property
    def executor(self) -> Executor:
        """Return the pool, built at the size the setting names now."""
        with self._lock:
            if self._executor is None:
                self._executor = _Workers(PoolLimits.workers().size, "next-worker")
            return self._executor

    def submit[**P, R](
        self, func: Callable[P, R], *args: P.args, **kwargs: P.kwargs
    ) -> Future[R]:
        """Queue a call from any thread, with fresh database links around it."""
        return self.executor.submit(_fresh_links(func, *args, **kwargs))

    async def run[**P, R](
        self, func: Callable[P, R], *args: P.args, **kwargs: P.kwargs
    ) -> R:
        """Run a call on the pool and await it from the event loop."""
        return await run_pooled(self.executor, func, *args, **kwargs)

    def reset(self) -> None:
        """Retire the threads once the queued calls ran, building anew on next use."""
        with self._lock:
            executor, self._executor = self._executor, None
        if executor is not None:
            executor.shutdown()

    def forget(self) -> None:
        """Drop the pool a forked child inherits, whose threads never ran in it."""
        self._executor = None
        self._lock = lock()


worker_pool = WorkerPool()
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
        outcome = await run_pooled(executor, handler, event)
        if inspect.isawaitable(outcome):
            await outcome

    def _returned(self, loop: asyncio.AbstractEventLoop) -> None:
        """Give the thread back from wherever its call ended, the lease on `loop`."""
        self._pool.release(self._share)
        if self._lease is not None:
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(self._lease.give)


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
        self._executor: _Workers | None = None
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
                self._executor = _Workers(limits.size, "next-handler")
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


def _fresh_links[**P, R](
    func: Callable[P, R], *args: P.args, **kwargs: P.kwargs
) -> Callable[[], R]:
    """Wrap a call in `close_old_connections`, as a request cycle would."""

    def call() -> R:
        close_old_connections()
        try:
            return func(*args, **kwargs)
        finally:
            close_old_connections()

    return call


class PooledSignal(Signal):
    """A signal whose async send runs its receivers off the loop, on the shared pool.

    Django's `send_robust` runs on a pool thread and hands async receivers back.
    """

    @override
    async def asend_robust(self, sender: object, **named: object) -> _Responses:
        """Send off the loop, nothing at all while no receiver listens to `sender`."""
        if not self.has_listeners(sender):
            return []
        return await run_detached(self.send_robust, sender, **named)


__all__ = [
    "HandlerPool",
    "Lease",
    "PoolThread",
    "PooledSignal",
    "ThreadShare",
    "WorkerPool",
    "handler_pool",
    "run_detached",
    "run_pooled",
    "worker_pool",
]
