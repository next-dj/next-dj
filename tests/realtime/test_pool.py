import asyncio
import contextlib
import contextvars
import os
import sys
import threading
from collections.abc import Callable
from concurrent.futures import Executor

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError, InterfaceError

from next.realtime.limits import PoolLimits
from next.realtime.pool import HandlerPool, Lease, PooledSignal, WorkerPool
from next.testing import capture_signals, override_next_settings
from next.transactions import connections as thread_connections
from tests.support.starts import Request, held, spied_starts
from tests.support.waits import QUIET, WAIT, until_loop


class _Slotted:
    """A sender no weak reference reaches, as a handler object with bare slots."""

    __slots__ = ()


@pytest.mark.parametrize("asynchronous", [False, True])
def test_an_uncached_signal_reaches_a_sender_without_weak_references(
    *, asynchronous: bool
) -> None:
    signal = PooledSignal()
    sender = _Slotted()
    with capture_signals(signal) as recorder:
        for _ in range(2):
            if asynchronous:
                asyncio.run(signal.asend_robust(sender=sender, n=1))
            else:
                signal.send_robust(sender=sender, n=1)
    assert [event.sender for event in recorder] == [sender, sender]


async def test_an_async_send_without_receivers_stays_on_the_loop() -> None:
    signal = PooledSignal(use_caching=True)
    assert await signal.asend_robust(sender=_Slotted) == []


async def test_an_async_send_runs_sync_receivers_off_and_async_ones_on_the_loop() -> (
    None
):
    signal = PooledSignal(use_caching=True)
    seen: dict[str, bool] = {}

    def blocking(**kwargs: object) -> str:
        seen["blocking"] = threading.current_thread() is threading.main_thread()
        return "sync"

    async def waiting(**kwargs: object) -> str:
        seen["waiting"] = threading.current_thread() is threading.main_thread()
        return "async"

    def failing(**kwargs: object) -> None:
        raise LookupError

    signal.connect(blocking, weak=False)
    signal.connect(waiting, weak=False)
    signal.connect(failing, weak=False)
    try:
        responses = await signal.asend_robust(sender=_Slotted)
    finally:
        for receiver in (blocking, waiting, failing):
            signal.disconnect(receiver)
    assert seen == {"blocking": False, "waiting": True}
    assert responses[0] == (blocking, "sync")
    assert isinstance(responses[1][1], LookupError)
    assert responses[2] == (waiting, "async")


def test_a_worker_starts_outside_the_context_of_the_submitter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = spied_starts(monkeypatch)
    pool = HandlerPool()

    def submit() -> int:
        held.set(Request())
        return pool.executor.submit(lambda: 42).result(5)

    try:
        assert contextvars.Context().run(submit) == 42
    finally:
        pool.executor.shutdown()
    assert seen == [None]


def test_a_reset_pool_runs_on_fresh_threads_at_the_new_size() -> None:
    pool = HandlerPool()
    executor = pool.executor
    with override_next_settings(REALTIME={"HANDLER_POOL": {"SIZE": 3, "SHARE": 2}}):
        pool.reset()
        assert pool.executor is not executor
        assert pool.limits == PoolLimits(3, 2)
    pool.executor.shutdown()


def test_a_forked_pool_forgets_its_threads_and_claims() -> None:
    pool = HandlerPool()
    executor = pool.executor
    pool.forget()
    assert pool.executor is not executor
    assert pool.busy == 0
    executor.shutdown()


async def test_a_thread_given_back_on_the_loop_returns_to_its_lease() -> None:
    pool = HandlerPool()
    share = pool.share()
    released: list[bool] = []
    with Lease(share, lambda: released.append(True)):
        thread = await pool.claim()
        assert (share.busy, pool.busy) == (1, 1)
        thread.give()
        assert (share.busy, pool.busy) == (0, 0)
        assert released == []
    assert released == [True]


@pytest.mark.parametrize(
    ("setting", "limits"),
    [
        ({}, PoolLimits(min(32, (os.cpu_count() or 1) + 4), 0)),
        ({"SIZE": 1}, PoolLimits(1, 1)),
        ({"SIZE": 9}, PoolLimits(9, 2)),
        ({"SIZE": 4, "SHARE": 9}, PoolLimits(4, 4)),
        ({"SIZE": 8, "SHARE": 3}, PoolLimits(8, 3)),
    ],
)
def test_a_connection_takes_a_quarter_of_the_pool_unless_set(
    setting: dict[str, int], limits: PoolLimits
) -> None:
    with override_next_settings(REALTIME={"HANDLER_POOL": setting}):
        found = PoolLimits.handlers()
    assert found.size == limits.size
    assert found.share == (limits.share or max(1, limits.size // 4))


@pytest.mark.parametrize(
    "setting", [{"SIZE": 0}, {"SHARE": True}, {"OTHER": 1}, "big", {"SIZE": 2000}]
)
def test_a_misfit_pool_setting_refuses(setting: object) -> None:
    with (
        override_next_settings(REALTIME={"HANDLER_POOL": setting}),
        pytest.raises(ImproperlyConfigured, match="HANDLER_POOL"),
    ):
        PoolLimits.handlers()


def test_a_misfit_worker_pool_setting_refuses() -> None:
    with (
        override_next_settings(REALTIME={"WORKER_POOL": {"SIZE": -1}}),
        pytest.raises(ImproperlyConfigured, match="WORKER_POOL"),
    ):
        PoolLimits.workers()


async def _claimed(
    pool: HandlerPool, lease: Lease, order: list[str], name: str
) -> None:
    with lease:
        thread = await pool.claim()
    order.append(name)
    thread.give()


async def test_freed_threads_go_round_robin_so_busy_connections_starve_no_one() -> None:
    order: list[str] = []
    with override_next_settings(REALTIME={"HANDLER_POOL": {"SIZE": 2, "SHARE": 1}}):
        pool = HandlerPool()
        hogs = [Lease(pool.share(), lambda: None) for _ in range(2)]
        held = []
        for hog in hogs:
            with hog:
                held.append(await pool.claim())
        waiting = [
            asyncio.ensure_future(_claimed(pool, hogs[0], order, "hog-a")),
            asyncio.ensure_future(_claimed(pool, hogs[1], order, "hog-b")),
        ]
        await asyncio.sleep(0)
        quiet = Lease(pool.share(), lambda: None)
        waiting.append(asyncio.ensure_future(_claimed(pool, quiet, order, "quiet")))
        await asyncio.sleep(QUIET)
        assert order == []
        held[0].give()
        await until_loop(lambda: bool(order))
        held[1].give()
        await asyncio.gather(*waiting)
    assert order[0] == "quiet"
    assert sorted(order) == ["hog-a", "hog-b", "quiet"]


async def test_a_cancelled_claim_leaves_the_queue_and_a_granted_one_passes_on() -> None:
    with override_next_settings(REALTIME={"HANDLER_POOL": {"SIZE": 1}}):
        pool = HandlerPool()
        first = await pool.claim()
        waiting = asyncio.ensure_future(pool.claim())
        await asyncio.sleep(0)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        granted = asyncio.ensure_future(pool.claim())
        await asyncio.sleep(0)
        first.give()
        granted.cancel()
        with pytest.raises(asyncio.CancelledError):
            await granted
        await until_loop(lambda: pool.busy == 0)
        last = await pool.claim()
        last.give()
        assert pool.busy == 0


def test_a_grant_to_a_closed_loop_takes_the_thread_back() -> None:
    pool = HandlerPool()
    with override_next_settings(REALTIME={"HANDLER_POOL": {"SIZE": 1}}):
        thread = asyncio.run(pool.claim())
        claim = pool.claim()

        async def queue() -> None:
            claim.send(None)

        asyncio.run(queue())
        thread.give()
        claim.close()
    assert pool.busy == 0


async def test_a_larger_size_after_a_reset_wakes_the_queued_claims() -> None:
    with override_next_settings(REALTIME={"HANDLER_POOL": {"SIZE": 1}}):
        pool = HandlerPool()
        held = await pool.claim()
        waiting = asyncio.ensure_future(pool.claim())
        await asyncio.sleep(0)
        with override_next_settings(REALTIME={"HANDLER_POOL": {"SIZE": 2}}):
            pool.reset()
            assert pool.limits.size == 2
            second = await waiting
        held.give()
        second.give()


def test_a_worker_pool_is_built_once_and_dropped_by_a_reset_or_fork() -> None:
    pool = WorkerPool()
    executor = pool.executor
    assert pool.executor is executor
    assert asyncio.run(pool.run(lambda: 7)) == 7
    assert pool.submit(lambda: 8).result(5) == 8
    pool.reset()
    assert pool.executor is not executor
    pool.reset()
    pool.forget()
    pool.reset()


async def test_a_claim_cancelled_after_its_grant_passes_the_thread_on() -> None:
    with override_next_settings(REALTIME={"HANDLER_POOL": {"SIZE": 1}}):
        pool = HandlerPool()
        held = await pool.claim()
        waiting = asyncio.ensure_future(pool.claim())
        await asyncio.sleep(0)
        held.give()
        await asyncio.sleep(0)
        waiting.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await waiting
        await until_loop(lambda: pool.busy == 0)


async def test_a_thread_returned_after_a_reset_frees_its_share() -> None:
    pool = HandlerPool()
    held = await pool.claim()
    pool.reset()
    held.give()
    assert pool.busy == 0


class _Connection:
    """A database connection that records the thread closing it, failing if told to."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.closed_on: threading.Thread | None = None

    def close(self) -> None:
        self.closed_on = threading.current_thread()
        if self.error is not None:
            raise self.error


class _Connections:
    """Stand-in for `django.db.connections`, holding connections per thread."""

    def __init__(self) -> None:
        self._held = threading.local()

    def hold(self, *held: _Connection) -> threading.Thread:
        self._held.connections = list(held)
        return threading.current_thread()

    def all(self, *, initialized_only: bool = False) -> list[_Connection]:
        return getattr(self._held, "connections", [])


def _single(kind: type[WorkerPool | HandlerPool]) -> WorkerPool | HandlerPool:
    with override_next_settings(
        REALTIME={"WORKER_POOL": {"SIZE": 1}, "HANDLER_POOL": {"SIZE": 1}}
    ):
        built = kind()
        assert built.executor is not None
    return built


@pytest.mark.parametrize("kind", [WorkerPool, HandlerPool])
@pytest.mark.parametrize("error", [DatabaseError, InterfaceError])
def test_a_reset_joins_each_thread_once_it_closed_every_connection(
    monkeypatch: pytest.MonkeyPatch,
    kind: type[WorkerPool | HandlerPool],
    error: type[Exception],
) -> None:
    connections = _Connections()
    monkeypatch.setattr(thread_connections, "connections", connections)
    failing, closing = _Connection(error("gone")), _Connection()
    pool = _single(kind)
    thread = pool.executor.submit(connections.hold, failing, closing).result(WAIT)
    pool.reset()
    assert not thread.is_alive()
    assert (failing.closed_on, closing.closed_on) == (thread, thread)


@pytest.mark.parametrize("kind", [WorkerPool, HandlerPool])
def test_a_reset_from_a_pool_thread_retires_it_without_joining_itself(
    kind: type[WorkerPool | HandlerPool],
) -> None:
    pool = _single(kind)

    def retire() -> threading.Thread:
        pool.reset()
        return threading.current_thread()

    thread = pool.executor.submit(retire).result(WAIT)
    thread.join(WAIT)
    assert not thread.is_alive()


@pytest.mark.parametrize("kind", [WorkerPool, HandlerPool])
async def test_a_reset_on_a_loop_thread_retires_the_threads_without_joining_them(
    kind: type[WorkerPool | HandlerPool],
) -> None:
    pool = _single(kind)
    gate, started = threading.Event(), threading.Event()

    def block() -> threading.Thread:
        started.set()
        gate.wait(WAIT)
        return threading.current_thread()

    call = pool.executor.submit(block)
    assert started.wait(WAIT)
    pool.reset()
    assert not call.done()
    gate.set()
    thread = call.result(WAIT)
    thread.join(WAIT)
    assert not thread.is_alive()


def _blocked(executor: Executor, gate: threading.Event) -> None:
    started = threading.Event()

    def block() -> bool:
        started.set()
        return gate.wait(WAIT)

    executor.submit(block)
    assert started.wait(WAIT)


def test_a_shut_down_pool_cancels_the_queued_calls_and_refuses_new_ones() -> None:
    executor = _single(WorkerPool).executor
    gate = threading.Event()
    _blocked(executor, gate)
    queued = executor.submit(int, "1")
    executor.shutdown(wait=False)
    executor.shutdown(wait=False, cancel_futures=True)
    with pytest.raises(RuntimeError, match="shut down"):
        executor.submit(int, "2")
    gate.set()
    executor.shutdown()
    assert queued.cancelled()


def test_a_thread_whose_call_raised_an_interrupt_serves_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    executor = _single(WorkerPool).executor
    exiting = executor.submit(sys.exit)
    with pytest.raises(RuntimeError, match="interrupted"):
        exiting.result(WAIT)
    assert executor.submit(threading.current_thread).result(WAIT).is_alive()
    executor.shutdown()
    assert "raised an interrupt" in caplog.text


@pytest.mark.parametrize(
    "drop",
    [
        pytest.param(lambda running, _executor: running.cancel(), id="cancelled"),
        pytest.param(
            lambda _running, executor: executor.shutdown(
                wait=False, cancel_futures=True
            ),
            id="shut-down",
        ),
    ],
)
async def test_a_call_dropped_while_queued_gives_its_thread_back(
    drop: Callable[[asyncio.Task[None], Executor], object],
) -> None:
    with override_next_settings(REALTIME={"HANDLER_POOL": {"SIZE": 1}}):
        pool = HandlerPool()
        executor = pool.executor
    gate = threading.Event()
    _blocked(executor, gate)
    released: list[bool] = []
    ran: list[str] = []
    with Lease(pool.share(), lambda: released.append(True)):
        thread = await pool.claim()
        running = asyncio.Task(
            thread.run(ran.append, "event"),
            loop=asyncio.get_running_loop(),
            eager_start=True,
        )
    drop(running, executor)
    with pytest.raises(asyncio.CancelledError):
        await running
    await until_loop(lambda: bool(released))
    assert pool.busy == 0
    gate.set()
    await asyncio.to_thread(executor.shutdown)
    assert ran == []


async def test_a_call_the_stopped_pool_refuses_gives_its_thread_back() -> None:
    pool = HandlerPool()
    released: list[bool] = []
    ran: list[str] = []
    with Lease(pool.share(), lambda: released.append(True)):
        thread = await pool.claim()
    pool.executor.shutdown(wait=False)
    with pytest.raises(RuntimeError, match="shut down"):
        await thread.run(ran.append, "event")
    await until_loop(lambda: bool(released))
    assert (pool.busy, ran) == (0, [])
