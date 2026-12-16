"""The threads the framework runs blocking work on, never a loop's default executor.

A thread of its own closes the database links its calls open, a borrowed one may not.
"""

import asyncio
import atexit
import functools
import logging
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import Executor, Future
from contextlib import suppress
from contextvars import copy_context
from queue import Empty, SimpleQueue
from typing import Any, Final, override

from next.caches import FORK, SERIALS, lock
from next.connections import checked, close_connections

from .hops import hop_on, unmarked
from .loop import running_loop
from .tasks import StealableTask, contextless


logger = logging.getLogger(__name__)

JOIN_TIMEOUT: Final = 5.0
"""The seconds a shutdown waits for its threads in all, so none hangs it."""

_STOPPED: Final = "The worker pool was shut down, so it runs no new call."


def default_size() -> int:
    """Size a pool like the default executor of an event loop."""
    return min(32, (os.cpu_count() or 1) + 4)


class Workers(Executor):
    """Threads started on demand up to `size`, each call between fresh database links.

    A call closes the links it left broken or obsolete, an exiting thread all of them.
    """

    def __init__(self, size: int, name: str) -> None:
        """Start without threads, naming each one after `name`."""
        self._size = size
        self._name = name
        self._queue: SimpleQueue[StealableTask[Any] | None] = SimpleQueue()
        self._idle = threading.Semaphore(0)
        self._lock = lock()
        self._threads: list[threading.Thread] = []
        self._discarded: set[str] = set()
        self._stopped = False

    @override
    def submit[**P, R](
        self, fn: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
    ) -> Future[R]:
        """Queue the call and start a thread for it unless one idles, in no context."""
        call = functools.partial(fn, *args, **kwargs)
        task = StealableTask(
            functools.partial(contextless, checked, call, self._discarded)
        )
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

        Each call starts without the loop markers of the last, and a cancellation or an
        interrupt it raised already settled its future, so the thread serves on.
        """
        while (task := self._queue.get()) is not None:
            try:
                with suppress(asyncio.CancelledError):
                    unmarked(task.run)
            except BaseException:
                logger.exception("A worker pool call raised an interrupt.")
            del task
            self._idle.release()
        close_connections()


def _join(threads: tuple[threading.Thread, ...]) -> None:
    """Join `threads` up to `JOIN_TIMEOUT` in all, skipping the calling thread.

    A loop thread joins none, as a pool call hopping back onto its loop would stall it.
    """
    if running_loop() is not None:
        return
    current = threading.current_thread()
    deadline = time.monotonic() + JOIN_TIMEOUT
    for thread in threads:
        if thread is not current:
            thread.join(max(0.0, deadline - time.monotonic()))


class WorkerPool:
    """`Workers` built on first use at the size `size` reads, anew after a reset."""

    __slots__ = ("__weakref__", "_executor", "_lock", "_name", "_size")

    def __init__(self, name: str, size: Callable[[], int]) -> None:
        """Start without threads until the first call."""
        self._name = name
        self._size = size
        self._lock = lock()
        self._executor: Workers | None = None

    @property
    def executor(self) -> Executor:
        """Return the threads, built at the size read now on first use."""
        with self._lock:
            if self._executor is None:
                self._executor = Workers(self._size(), self._name)
            return self._executor

    def submit[**P, R](
        self, func: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
    ) -> Future[R]:
        """Queue a call from any thread."""
        return self.executor.submit(func, *args, **kwargs)

    async def run[**P, R](
        self, func: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
    ) -> R:
        """Run a call as `sync_to_async` does, so it may call back into the loop."""
        return await hop_on(functools.partial(func, *args, **kwargs), self.executor)()

    async def offload[**P, R](
        self, func: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
    ) -> R:
        """Run code that never calls back into a loop, about as cheap as `to_thread`."""
        call = functools.partial(copy_context().run, func, *args, **kwargs)
        return await asyncio.wrap_future(self.executor.submit(call))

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


shared_pool = WorkerPool("next-shared", default_size)
"""The threads for blocking work that no bounded pool of its own takes."""

FORK.attach(shared_pool.forget)
atexit.register(shared_pool.reset)


__all__ = ["JOIN_TIMEOUT", "WorkerPool", "Workers", "default_size", "shared_pool"]
