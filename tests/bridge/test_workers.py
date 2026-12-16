import asyncio
import contextvars
import logging
import os
import sys
import threading
from collections.abc import Callable

import pytest
from asgiref.sync import SyncToAsync, async_to_sync
from django.contrib.auth import get_user_model
from django.db import DatabaseError, InterfaceError, transaction

from next.bridge.workers import WorkerPool, Workers, default_size, shared_pool
from tests.support.connections import Connection, Connections, fake_thread_connections
from tests.support.pools import blocked
from tests.support.starts import Request, held, spied_starts
from tests.support.waits import WAIT


_marked: contextvars.ContextVar[str] = contextvars.ContextVar("marked")


def _one(name: str = "test") -> WorkerPool:
    return WorkerPool(name, lambda: 1)


@pytest.fixture()
def connections(monkeypatch: pytest.MonkeyPatch) -> Connections:
    return fake_thread_connections(monkeypatch)


def test_a_worker_starts_outside_the_context_of_the_submitter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = spied_starts(monkeypatch)
    executor = Workers(1, "test")

    def submit() -> int:
        held.set(Request())
        return executor.submit(lambda: 42).result(WAIT)

    try:
        assert contextvars.Context().run(submit) == 42
    finally:
        executor.shutdown()
    assert seen == [None]


def test_each_call_runs_between_the_connection_checks_of_a_request(
    connections: Connections,
) -> None:
    opened = Connection()
    executor = Workers(1, "test")
    try:
        executor.submit(connections.hold, opened).result(WAIT)
        after_first = opened.refreshed
        executor.submit(int).result(WAIT)
    finally:
        executor.shutdown()
    assert (after_first, opened.refreshed) == (1, 3)


@pytest.mark.parametrize("error", [DatabaseError, InterfaceError])
def test_a_failing_connection_check_never_fails_the_call(
    connections: Connections, error: type[Exception]
) -> None:
    failing = Connection(error=error("gone"))
    executor = Workers(1, "test")
    try:
        executor.submit(connections.hold, failing).result(WAIT)
        assert executor.submit(int, "7").result(WAIT) == 7
    finally:
        executor.shutdown()
    assert failing.refreshed == 3


@pytest.mark.django_db(transaction=True)
def test_an_atomic_block_a_call_left_open_never_reaches_the_next_call(
    caplog: pytest.LogCaptureFixture,
) -> None:
    executor = Workers(1, "test")

    def leave_open() -> None:
        transaction.atomic().__enter__()
        get_user_model().objects.count()

    def read() -> tuple[int, bool]:
        count = get_user_model().objects.count()
        return count, transaction.get_connection().in_atomic_block

    try:
        with caplog.at_level(logging.WARNING, logger="next.connections"):
            for _ in range(2):
                executor.submit(leave_open).result(WAIT)
                assert executor.submit(read).result(WAIT) == (0, False)
    finally:
        executor.shutdown()
    warnings = [r for r in caplog.records if "inside an atomic block" in r.message]
    assert len(warnings) == 1


async def test_a_call_starts_without_the_loop_markers_of_the_last() -> None:
    pool = _one()
    try:
        await pool.run(int)
        marks = pool.submit(lambda: dict(vars(SyncToAsync.threadlocal))).result(WAIT)
    finally:
        pool.reset()
    assert marks == {}


def test_a_call_starts_in_a_context_of_its_own() -> None:
    pool = _one()
    try:
        pool.submit(_marked.set, "first").result(WAIT)
        seen = pool.submit(_marked.get, "unset").result(WAIT)
    finally:
        pool.reset()
    assert seen == "unset"


@pytest.mark.parametrize("error", [DatabaseError, InterfaceError])
def test_a_shutdown_joins_each_thread_once_it_closed_every_connection(
    connections: Connections, error: type[Exception]
) -> None:
    failing, closing = Connection(error=error("gone")), Connection()
    executor = Workers(1, "test")
    thread = executor.submit(connections.hold, failing, closing).result(WAIT)
    executor.shutdown()
    assert not thread.is_alive()
    assert (failing.closed_on, closing.closed_on) == (thread, thread)


def test_a_shutdown_from_a_pool_thread_retires_it_without_joining_itself() -> None:
    executor = Workers(1, "test")

    def retire() -> threading.Thread:
        executor.shutdown()
        return threading.current_thread()

    thread = executor.submit(retire).result(WAIT)
    thread.join(WAIT)
    assert not thread.is_alive()


async def test_a_shutdown_on_a_loop_thread_retires_the_threads_without_joining() -> (
    None
):
    executor = Workers(1, "test")
    gate, started = threading.Event(), threading.Event()

    def block() -> threading.Thread:
        started.set()
        gate.wait(WAIT)
        return threading.current_thread()

    call = executor.submit(block)
    assert started.wait(WAIT)
    executor.shutdown()
    assert not call.done()
    gate.set()
    thread = call.result(WAIT)
    thread.join(WAIT)
    assert not thread.is_alive()


def test_a_shut_down_pool_cancels_the_queued_calls_and_refuses_new_ones() -> None:
    executor = Workers(1, "test")
    gate = threading.Event()
    blocked(executor, gate)
    queued = executor.submit(int, "1")
    executor.shutdown(wait=False)
    executor.shutdown(wait=False, cancel_futures=True)
    with pytest.raises(RuntimeError, match="shut down"):
        executor.submit(int, "2")
    gate.set()
    executor.shutdown()
    assert queued.cancelled()


def _cancel() -> None:
    raise asyncio.CancelledError


@pytest.mark.parametrize(
    ("work", "settled", "logged"),
    [
        pytest.param(sys.exit, RuntimeError, True, id="interrupt"),
        pytest.param(_cancel, asyncio.CancelledError, False, id="cancellation"),
    ],
)
def test_a_thread_whose_call_raised_a_base_exception_serves_on(
    caplog: pytest.LogCaptureFixture,
    work: Callable[[], None],
    settled: type[BaseException],
    *,
    logged: bool,
) -> None:
    executor = Workers(1, "test")
    raised = executor.submit(work)
    with pytest.raises(settled):
        raised.result(WAIT)
    assert executor.submit(threading.current_thread).result(WAIT).is_alive()
    executor.shutdown()
    assert ("raised an interrupt" in caplog.text) is logged


@pytest.mark.parametrize("drop", ["reset", "forget"])
def test_a_pool_builds_its_threads_anew_after_a_reset_or_a_fork(drop: str) -> None:
    sizes: list[int] = []

    def size() -> int:
        sizes.append(1)
        return 1

    pool = WorkerPool("test", size)
    built = pool.executor
    assert pool.executor is built
    getattr(pool, drop)()
    assert pool.executor is not built
    assert sizes == [1, 1]
    pool.reset()


def test_a_keyword_named_func_reaches_the_call() -> None:
    pool = _one()
    try:
        assert pool.submit(dict, func=1).result(WAIT) == {"func": 1}
    finally:
        pool.reset()


async def test_offload_runs_in_a_copy_of_the_callers_context_on_a_shared_thread() -> (
    None
):
    _marked.set("caller")

    def read() -> tuple[str, str]:
        seen = _marked.get()
        _marked.set("thread")
        return seen, threading.current_thread().name

    seen, name = await shared_pool.offload(read)
    assert (seen, name.startswith("next-shared-")) == ("caller", True)
    assert _marked.get() == "caller"


async def test_run_hops_as_sync_to_async_so_a_call_reaches_the_running_loop() -> None:
    async def current() -> asyncio.AbstractEventLoop:
        return asyncio.get_running_loop()

    reached = await shared_pool.run(async_to_sync(current))
    assert reached is asyncio.get_running_loop()


@pytest.mark.parametrize(
    ("cpus", "size"),
    [
        pytest.param(None, 5, id="unknown"),
        pytest.param(4, 8, id="few"),
        pytest.param(64, 32, id="capped"),
    ],
)
def test_the_default_size_matches_a_loops_default_executor(
    monkeypatch: pytest.MonkeyPatch, cpus: int | None, size: int
) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: cpus)
    assert default_size() == size
