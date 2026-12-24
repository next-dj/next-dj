import asyncio
import logging
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from contextvars import Context, ContextVar, copy_context
from functools import partial
from unittest.mock import Mock, patch

import pytest
from asgiref.local import Local
from asgiref.sync import ThreadSensitiveContext, async_to_sync, sync_to_async
from django.contrib.auth.models import Group
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.test import override_settings
from django.utils import translation

from next.bridge import context, drive
from next.bridge.context import ContextSnapshot
from next.bridge.deadline import deadline
from next.bridge.hops import QuitParentExecutor
from next.bridge.loop import background_loop
from next.connections import close_connections
from next.deps import DependencyCycleError, Loader, MissingKeyError, rows
from next.deps.cache import RequestMemo, request_memo
from next.deps.loader import _HUB, _hub, _loaders, drain_loaders, open_loaders
from next.deps.objects import visible_rows
from next.deps.runner import run_isolated, segment_runner
from next.deps.scope import RequestScope
from next.deps.signals import batch_finished, batch_started
from next.testing import ManualClock, make_resolution_context
from tests.support.deps import counted
from tests.support.errors import BackendDownError, HaltError
from tests.support.waits import until_loop


CLOSED = "scope is closed"
WAIT = 5.0
QUIET = 0.05

marker: ContextVar[str] = ContextVar("marker", default="unset")
request_local = Local()


class Clash:
    """A key every other `Clash` collides with, whose comparison raises `error`."""

    def __init__(self, error: BaseException | None = None) -> None:
        """Hold the error a comparison raises, None to compare by identity."""
        self.error = error

    def __hash__(self) -> int:
        """Collide with every other `Clash`."""
        return 1

    def __eq__(self, other: object) -> bool:
        """Raise the error of either side, or match by identity."""
        if self.error is not None or (
            isinstance(other, Clash) and other.error is not None
        ):
            raise self.error or other.error
        return other is self


def scoped() -> RequestScope:
    scope = RequestScope()
    request_memo.set(RequestMemo(scope))
    return scope


def open_request(*, runner=None, opened=False) -> RequestScope:
    """Open one request on the running loop, routing segments through `runner`."""
    scope = scoped()
    if runner is not None:
        segment_runner.set(runner)
    if opened:
        open_loaders(scope, ContextSnapshot(copy_context()))
    return scope


class LostRace:
    """A lock granted only after another caller made the hub of the request."""

    def __init__(self, scope: RequestScope, loop: asyncio.AbstractEventLoop) -> None:
        """Hold the loader state to race on and the real lock that takes over."""
        self.state = _loaders(scope)
        self.loop = loop
        self.lock = threading.Lock()
        self.winner: object = None

    def __enter__(self) -> None:
        """Let the winner make the hub through the real lock, then take that lock."""
        self.state._lock = self.lock
        self.winner = self.state.made(self.loop)
        self.lock.acquire()

    def __exit__(self, *exc_info: object) -> None:
        """Release the real lock."""
        self.lock.release()


def recording(calls: list[list[object]]) -> Callable[[Sequence[int]], dict[int, int]]:
    def batch(keys: Sequence[int]) -> dict[int, int]:
        calls.append(list(keys))
        return {key: key * 10 for key in keys}

    return batch


async def inline(segment):
    return segment()


async def on_thread(segment):
    return await asyncio.to_thread(segment)


def stuck_runner(reached: asyncio.Event):
    async def stuck(segment):
        reached.set()
        await asyncio.Event().wait()

    return stuck


def rejecting_runner(reached: asyncio.Event, reject: asyncio.Event):
    """Return a runner that holds a call until `reject`, then fails it unserved."""

    async def rejecting(segment):
        reached.set()
        await reject.wait()
        msg = "The request thread no longer serves this coroutine."
        raise RuntimeError(msg)

    return rejecting


async def waiting_through(runner, loader: Loader[int, int], key: int) -> object:
    """Load `key` from a loop task whose route runs segments through `runner`."""
    segment_runner.set(runner)
    return await loader.load(key)


def unstoppable_runner(reached: asyncio.Event, release: asyncio.Event):
    """Return a runner whose call outlives a cancel, as a thread call does, then fails."""

    async def unstoppable(segment):
        reached.set()
        while not release.is_set():
            with suppress(asyncio.CancelledError):
                await release.wait()
        raise BackendDownError

    return unstoppable


async def _load_on_a_pool(loader: Loader[int, object]) -> object:
    """Load key 2 from a pool thread that claims the batch, in a request opened here."""
    scope = open_request(opened=True)
    with ThreadPoolExecutor(1) as pool:
        load = sync_to_async(
            partial(loader.load_sync, 2), thread_sensitive=False, executor=pool
        )
        try:
            return await asyncio.wait_for(load(), WAIT)
        finally:
            await scope.close()


def on_threads(pool: ThreadPoolExecutor, *calls: Callable[[], object]):
    loop = asyncio.get_running_loop()
    return [loop.run_in_executor(pool, copy_context().run, call) for call in calls]


async def next_turn() -> None:
    """Yield once, so every task step scheduled before this call runs first."""
    loop = asyncio.get_running_loop()
    turn = loop.create_future()
    loop.call_soon(turn.set_result, None)
    await turn


async def polled(ready: Callable[[], bool]) -> None:
    """Yield to the loop until `ready` holds, as a thread moves on its own."""
    for _ in range(5000):
        if ready():
            return
        await asyncio.sleep(0.001)
    pytest.fail("the thread never got there")


def outcome(call: Callable[[], object]) -> object:
    try:
        return call()
    except (RuntimeError, TypeError) as error:
        return error


def outcome_of(call: Callable[[], object]) -> object:
    try:
        return call()
    except TimeoutError as error:
        return error


def cycle_of(call: Callable[[], object]) -> object:
    try:
        return call()
    except DependencyCycleError as error:
        return error


class TestBatching:
    """The keys of one request gather into as few batch calls as the limits allow."""

    async def test_concurrent_loads_share_one_batch(self) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls))
        open_request(runner=inline, opened=True)
        found = await asyncio.gather(*(loader.load(key) for key in (1, 2, 3)))
        assert found == [10, 20, 30]
        assert calls == [[1, 2, 3]]

    async def test_loads_from_the_loop_and_from_threads_share_one_batch(self) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls), max_batch=6, window=3600)
        open_request(runner=on_thread)
        threaded = (partial(loader.load_sync, key) for key in (4, 5, 6))
        with ThreadPoolExecutor(3) as pool:
            found = await asyncio.gather(
                *on_threads(pool, *threaded), *(loader.load(key) for key in (1, 2, 3))
            )
        assert found == [40, 50, 60, 10, 20, 30]
        assert [sorted(keys) for keys in calls] == [[1, 2, 3, 4, 5, 6]]

    async def test_a_blocking_segment_loads_in_the_batch_of_its_request(self) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls), max_batch=3, window=3600)

        def fill(_context: object) -> object:
            assert request_memo.get() is None
            return loader.load_sync(3)

        open_request(runner=on_thread)
        found = await asyncio.gather(
            loader.load(1),
            loader.load(2),
            run_isolated(fill, make_resolution_context()),
        )
        assert found == [10, 20, 30]
        assert [sorted(keys) for keys in calls] == [[1, 2, 3]]

    async def test_a_full_batch_closes_and_the_waiting_job_closes_the_rest(
        self,
    ) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls), max_batch=2, window=3600)
        scope = open_request(runner=inline, opened=True)
        with counted(scope, time.monotonic() + WAIT):
            found = await asyncio.gather(*(loader.load(key) for key in range(5)))
        assert found == [0, 10, 20, 30, 40]
        assert calls == [[0, 1], [2, 3], [4]]

    async def test_the_window_closes_a_batch_its_delay_after_the_first_key(
        self, monkeypatch
    ) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls))
        open_request(runner=inline, opened=True)
        loop = asyncio.get_running_loop()
        armed: list[tuple[float, Callable[..., object], tuple[object, ...]]] = []
        ready = asyncio.Event()
        real = loop.call_later

        def call_later(delay, callback, *args, **kwargs):
            armed.append((delay, callback, args))
            ready.set()
            return real(3600, callback, *args, **kwargs)

        monkeypatch.setattr(loop, "call_later", call_later)
        pending = [asyncio.create_task(loader.load(key)) for key in (1, 2)]
        await ready.wait()
        assert calls == []
        [(delay, close, args)] = armed
        close(*args)
        assert delay == 0.001
        assert await asyncio.gather(*pending) == [10, 20]
        assert calls == [[1, 2]]

    async def test_duplicate_keys_are_sent_once(self) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls))
        open_request(runner=inline)
        found = await asyncio.gather(loader.load(1), loader.load(1), loader.load(2))
        assert found == [10, 10, 20]
        assert calls == [[1, 2]]

    async def test_two_requests_never_share_a_batch(self) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls), window=3600)

        async def request():
            scope = open_request(runner=inline)
            with counted(scope, time.monotonic() + WAIT):
                return await asyncio.gather(loader.load(1), loader.load(2))

        assert await asyncio.gather(request(), request()) == [[10, 20], [10, 20]]
        assert calls == [[1, 2], [1, 2]]

    async def test_layers_and_their_threads_join_the_batches_of_the_root(self) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls), max_batch=4, window=3600)

        def on_layer(layer: RequestScope, key: int) -> object:
            request_memo.set(RequestMemo(layer))
            return loader.load_sync(key)

        async def through(scope: RequestScope, key: int) -> object:
            request_memo.set(RequestMemo(scope))
            return await loader.load(key)

        root = open_request(runner=on_thread)
        with ThreadPoolExecutor(1) as pool:
            found = await asyncio.gather(
                through(root.layer(), 1),
                through(root.layer(), 2),
                *on_threads(pool, partial(on_layer, root.layer(), 3)),
                through(root, 4),
            )
        assert found == [10, 20, 30, 40]
        assert [sorted(keys) for keys in calls] == [[1, 2, 3, 4]]

    def test_unset_limits_follow_the_loader_settings(self) -> None:
        loader = Loader(recording([]))
        assert (loader.max_batch, loader.window) == (500, 0.001)
        with override_settings(
            NEXT_FRAMEWORK={"LOADER": {"MAX_BATCH": 3, "WINDOW": "20ms"}}
        ):
            assert (loader.max_batch, loader.window) == (3, 0.02)
        assert (loader.max_batch, loader.window) == (500, 0.001)

    def test_a_misfit_loader_setting_raises(self) -> None:
        loader = Loader(recording([]))
        with (
            override_settings(
                NEXT_FRAMEWORK={"LOADER": {"MAX_BATCH": 0, "WINDOW": "soon"}}
            ),
            pytest.raises(ImproperlyConfigured, match=r"WINDOW.*MAX_BATCH"),
        ):
            _ = loader.max_batch

    def test_set_limits_win_over_the_loader_settings(self) -> None:
        loader = Loader(recording([]), max_batch=2, window=5)
        with override_settings(NEXT_FRAMEWORK={"LOADER": {"MAX_BATCH": 3}}):
            assert (loader.max_batch, loader.window) == (2, 5)

    def test_max_batch_takes_at_least_one_key(self) -> None:
        with pytest.raises(ValueError, match="max_batch of at least 1, got 0"):
            Loader(recording([]), max_batch=0)

    def test_an_async_generator_batch_is_refused(self) -> None:
        async def fetch(keys):
            yield {}

        with pytest.raises(TypeError, match="an async generator yields them"):
            Loader(fetch)

    async def test_an_async_batch_behind_a_partial_awaits(self) -> None:
        async def fetch(scale, keys):
            return [key * scale for key in keys]

        loader = Loader(partial(fetch, 3))
        assert loader.awaits
        open_request()
        assert await loader.load(2) == 6


class TestCountedJobs:
    """A batch closes once every counted job of the request waits on a key or left."""

    async def test_a_batch_stays_open_while_a_counted_job_still_runs(self) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls), window=3600)
        scope = open_request(runner=inline)
        go = asyncio.Event()
        deadline = time.monotonic() + WAIT

        async def job(key: int, gate: asyncio.Event | None = None) -> object:
            with counted(scope, deadline):
                if gate is not None:
                    await gate.wait()
                return await loader.load(key)

        first = asyncio.create_task(job(1))
        third = asyncio.create_task(job(3))
        second = asyncio.create_task(job(2, go))
        for _ in range(5):
            await next_turn()
        assert calls == []
        go.set()
        assert (await first, await second, await third) == (10, 20, 30)
        assert calls == [[1, 3, 2]]

    @pytest.mark.parametrize("ending", ["returns", "raises", "is cancelled"])
    async def test_a_job_ending_without_a_load_closes_the_batch(
        self, ending: str
    ) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls), window=3600)
        scope = open_request(runner=inline)
        go = asyncio.Event()
        deadline = time.monotonic() + WAIT

        async def loading() -> object:
            with counted(scope, deadline):
                return await loader.load(1)

        async def other() -> None:
            with counted(scope, deadline):
                await go.wait()
                if ending == "raises":
                    raise BackendDownError

        first = asyncio.create_task(loading())
        second = asyncio.create_task(other())
        for _ in range(5):
            await next_turn()
        assert calls == []
        if ending == "is cancelled":
            second.cancel()
        else:
            go.set()
        await asyncio.gather(second, return_exceptions=True)
        assert await first == 10
        assert calls == [[1]]

    async def test_a_job_past_its_deadline_stops_holding_the_batch(self) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls), window=3600)
        stuck = asyncio.Event()
        with ManualClock() as clock:
            scope = open_request(runner=inline)

            async def blocked() -> None:
                with counted(scope, 1.0):
                    await stuck.wait()

            async def loading() -> object:
                with counted(scope, 2.0):
                    return await loader.load(1)

            held = asyncio.create_task(blocked())
            pending = asyncio.ensure_future(loading())
            await until_loop(lambda: clock.armed == (1.0, 2.0))
            clock.advance(1.0)
            assert await asyncio.wait_for(pending, WAIT) == 10
            assert not held.done()
            stuck.set()
            await held
        assert calls == [[1]]

    async def test_a_waiting_job_past_its_deadline_holds_no_batch_open(self) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls), window=3600)
        scope = open_request(runner=inline)
        hold = asyncio.Event()

        # Past its deadline, the job leaves the count as it waits and holds no batch.
        async def late() -> object:
            with counted(scope, time.monotonic() - 1):
                value = await loader.load(1)
                await hold.wait()
                return value

        async def other() -> tuple[object, object]:
            with counted(scope, time.monotonic() + WAIT):
                return await loader.load(1), await loader.load(2)

        waiting = asyncio.create_task(late())
        assert await asyncio.wait_for(other(), WAIT) == (10, 20)
        assert not waiting.done()
        hold.set()
        assert await waiting == 10
        assert calls == [[1], [2]]

    async def test_a_load_after_the_deadline_waits_for_the_window(self) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls), window=0.01)
        scope = open_request(runner=inline)
        with counted(scope, time.monotonic() - 1):
            await asyncio.sleep(0.01)
            found = await asyncio.gather(loader.load(1), loader.load(2))
        assert found == [10, 20]
        assert calls == [[1, 2]]

    async def test_counted_threads_share_the_batch_they_all_wait_on(self) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls), window=3600)
        barrier = threading.Barrier(2, timeout=WAIT)

        def job(scope: RequestScope, key: int) -> object:
            with counted(scope, time.monotonic() + WAIT):
                barrier.wait()
                return loader.load_sync(key)

        scope = open_request(runner=on_thread)
        jobs = (partial(job, scope, key) for key in (1, 2))
        with ThreadPoolExecutor(2) as pool:
            found = await asyncio.wait_for(
                asyncio.gather(*on_threads(pool, *jobs)), WAIT
            )
        assert found == [10, 20]
        assert [sorted(keys) for keys in calls] == [[1, 2]]

    async def test_a_waiting_job_opening_another_batch_closes_it(self) -> None:
        calls: list[list[object]] = []
        second = Loader(recording(calls), window=3600)
        scope = open_request(runner=inline)
        started = asyncio.Event()
        release = asyncio.Event()

        async def held(keys):
            started.set()
            await release.wait()
            return {key: key for key in keys}

        first = Loader(held, window=3600)

        async def later() -> object:
            await started.wait()
            return await second.load(2)

        with counted(scope, time.monotonic() + 2 * WAIT):
            waiting = asyncio.create_task(first.load(1))
            value = await asyncio.wait_for(later(), WAIT)
            release.set()
            assert (await waiting, value) == (1, 20)
        assert calls == [[2]]

    async def test_a_load_inside_a_batch_function_closes_its_batch(self) -> None:
        calls: list[list[object]] = []

        async def fetch(keys):
            calls.append(list(keys))
            return {key: key * 10 for key in keys}

        inner = Loader(fetch, window=3600)

        async def nested(keys):
            values = await asyncio.gather(*(inner.load(key) for key in keys))
            return dict(zip(keys, values, strict=True))

        outer = Loader(nested, window=3600)
        scope = open_request()
        with counted(scope, time.monotonic() + 2 * WAIT):
            assert await asyncio.wait_for(outer.load(3), WAIT) == 30
        assert calls == [[3]]

    async def test_a_job_joining_a_key_another_job_loads_counts_as_waiting(
        self,
    ) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls), window=3600)
        scope = open_request(runner=inline)
        deadline = time.monotonic() + 2 * WAIT

        async def compute() -> object:
            return await loader.load(1)

        async def job() -> object:
            with counted(scope, deadline):
                return await scope.resolve("user", compute)

        assert await asyncio.wait_for(asyncio.gather(job(), job()), WAIT) == [10, 10]
        assert calls == [[1]]

    async def test_a_joiner_cut_short_stops_counting_as_waiting(self) -> None:
        scope = open_request()
        gate = asyncio.Event()
        deadline = time.monotonic() + WAIT

        async def gated() -> object:
            await gate.wait()
            return "ann"

        async def never() -> object:
            pytest.fail("a joiner computed the key")

        async def claiming() -> object:
            with counted(scope, deadline):
                return await scope.resolve("user", gated)

        claimant = asyncio.create_task(claiming())
        await next_turn()
        hub = _hub(scope, asyncio.get_running_loop())
        with counted(scope, deadline):
            joiner = asyncio.create_task(scope.resolve("user", never))
            await next_turn()
            parked = hub.jobs._parked
            joiner.cancel()
            with pytest.raises(asyncio.CancelledError):
                await joiner
            counts = (hub.jobs._jobs, parked, hub.jobs._parked)
        gate.set()
        assert counts == (2, 1, 0)
        assert await claimant == "ann"

    async def test_a_join_in_another_request_leaves_the_count_alone(self) -> None:
        scope = open_request()
        other = RequestScope()
        gate = asyncio.Event()

        async def gated() -> object:
            await gate.wait()
            return "ann"

        claimant = asyncio.create_task(other.resolve("user", gated))
        await next_turn()
        hub = _hub(scope, asyncio.get_running_loop())
        with counted(scope, time.monotonic() + WAIT):
            joiner = asyncio.create_task(other.resolve("user", gated))
            await next_turn()
            parked = hub.jobs._parked
            gate.set()
            value = await joiner
        assert (parked, value, await claimant) == (0, "ann", "ann")

    async def test_a_load_of_another_request_leaves_the_count_alone(self) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls), window=0.01)
        scope = open_request(runner=inline)
        with counted(scope, time.monotonic() + WAIT):
            request_memo.set(RequestMemo(RequestScope()))
            value = await loader.load(1)
        assert (value, scope._tree.slots[_HUB].hub) == (10, None)
        assert calls == [[1]]

    def test_a_job_on_a_scope_with_no_loop_counts_nothing(self) -> None:
        scope = RequestScope()
        with counted(scope, 0.0), counted(None, 0.0):
            pass
        assert scope._tree.slots == {}

    async def test_a_join_that_ends_before_any_load_counts_nothing(self) -> None:
        scope = open_request()
        deadline = time.monotonic() + WAIT

        async def compute() -> object:
            await next_turn()
            return "ann"

        async def job() -> object:
            with counted(scope, deadline):
                return await scope.resolve("user", compute)

        values = await asyncio.wait_for(asyncio.gather(job(), job()), WAIT)
        assert (values, scope._tree.slots[_HUB].hub) == (["ann", "ann"], None)

    def test_jobs_that_never_load_leave_the_loop_alone(self) -> None:
        loop = Mock(spec=asyncio.AbstractEventLoop)
        scope = RequestScope(loop=loop)
        open_loaders(scope, ContextSnapshot(copy_context()))
        with (
            counted(scope, time.monotonic() + WAIT),
            counted(scope, time.monotonic() + WAIT),
        ):
            pass
        assert loop.method_calls == []
        assert scope._tree.slots[_HUB].hub is None


class TestOutcomes:
    """Each key settles with its own value or error, memoised for the request."""

    async def test_a_request_serves_a_loaded_key_and_its_error_from_memory(
        self,
    ) -> None:
        calls: list[list[object]] = []

        def fetch(keys):
            calls.append(list(keys))
            return {key: key * 10 for key in keys if key != 2}

        loader = Loader(fetch)
        open_request(runner=inline)
        first = await loader.load(1)
        again = await loader.load(1)
        with pytest.raises(MissingKeyError) as missing:
            await loader.load(2)
        with pytest.raises(MissingKeyError) as memoised:
            await loader.load(2)
        assert (first, again) == (10, 10)
        assert memoised.value is missing.value
        assert calls == [[1], [2]]

    async def test_a_missing_key_fails_that_key_only_and_is_no_key_error(self) -> None:
        loader = Loader(lambda _keys: {1: "one"})
        open_request(runner=inline)
        found, missing = await asyncio.gather(
            loader.load(1), loader.load(2), return_exceptions=True
        )
        assert found == "one"
        assert isinstance(missing, MissingKeyError)
        assert isinstance(missing, LookupError)
        assert not isinstance(missing, KeyError)
        assert missing.key == 2
        assert str(missing) == "The batch function returned no value for the key 2."

    async def test_a_failing_batch_fails_every_key_once(self) -> None:
        calls: list[list[object]] = []

        def fetch(keys):
            calls.append(list(keys))
            raise BackendDownError

        loader = Loader(fetch)
        open_request(runner=inline)
        first, second = await asyncio.gather(
            loader.load(1), loader.load(2), return_exceptions=True
        )
        with pytest.raises(BackendDownError) as again:
            await loader.load(1)
        assert isinstance(first, BackendDownError)
        assert first is second
        assert again.value is first
        assert calls == [[1, 2]]

    async def test_a_failing_async_batch_fails_every_key(self) -> None:
        async def fetch(keys):
            raise BackendDownError

        loader = Loader(fetch)
        open_request()
        first, second = await asyncio.gather(
            loader.load(1), loader.load(2), return_exceptions=True
        )
        assert isinstance(first, BackendDownError)
        assert first is second

    async def test_an_interrupt_in_an_async_batch_fails_its_keys_and_is_logged(
        self, caplog
    ) -> None:
        async def fetch(keys):
            raise HaltError

        loader = Loader(fetch, max_batch=2, window=3600)
        scope = open_request()
        with caplog.at_level(logging.ERROR, logger="next.deps.loader"):
            loads = asyncio.gather(
                loader.load(1), loader.load(2), return_exceptions=True
            )
            await next_turn()
            [driver] = scope._tree.slots[_HUB].hub._drivers
            first, second = await loads
            await driver
        assert isinstance(first, HaltError)
        assert second is first
        [record] = [r for r in caplog.records if r.name == "next.deps.loader"]
        assert record.exc_info is not None
        assert record.exc_info[1] is first
        assert "raised HaltError" in record.getMessage()

    async def test_values_in_key_order_map_and_a_short_sequence_fails_every_key(
        self,
    ) -> None:
        ordered = Loader(lambda keys: [key * 2 for key in keys])
        short = Loader(lambda _keys: [])
        open_request(runner=inline)
        values = await asyncio.gather(ordered.load(1), ordered.load(2))
        first, second = await asyncio.gather(
            short.load(1), short.load(2), return_exceptions=True
        )
        assert values == [2, 4]
        assert isinstance(first, TypeError)
        assert first is second
        assert "a sequence of 2 values in key order, got list of 0." in str(first)

    @pytest.mark.parametrize("result", ["x", b"x", bytearray(b"x"), 7])
    def test_text_bytes_and_scalars_are_no_sequence_of_values(self, result) -> None:
        loader = Loader(lambda _keys: result)
        with pytest.raises(TypeError) as caught:
            loader.load_sync(1)
        assert str(caught.value).endswith(
            f"a sequence of 1 values in key order, got {type(result).__name__}."
        )

    async def test_cancelling_one_waiter_leaves_the_batch_to_the_others(self) -> None:
        calls: list[list[object]] = []
        started = asyncio.Event()
        gate = asyncio.Event()

        async def fetch(keys):
            calls.append(list(keys))
            started.set()
            await gate.wait()
            return {key: key * 10 for key in keys}

        loader = Loader(fetch, max_batch=2, window=3600)
        open_request(opened=True)
        cancelled = asyncio.create_task(loader.load(1))
        same = asyncio.create_task(loader.load(1))
        other = asyncio.create_task(loader.load(2))
        await started.wait()
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        gate.set()
        assert (await same, await other) == (10, 20)
        assert calls == [[1, 2]]

    async def test_a_runner_that_fails_fails_the_keys_of_its_batch(self) -> None:
        async def broken(segment):
            raise BackendDownError

        loader = Loader(recording([]))
        open_request(runner=broken)
        first, second = await asyncio.gather(
            loader.load(1), loader.load(2), return_exceptions=True
        )
        assert isinstance(first, BackendDownError)
        assert second is first


class TestRoutes:
    """A sync batch runs on the route of a loop waiter that still waits on it."""

    async def test_a_waiter_gone_before_the_close_lends_the_batch_no_route(
        self,
    ) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls), max_batch=2, window=3600)

        async def dead(segment):
            raise BackendDownError

        open_request()
        gone = asyncio.create_task(waiting_through(dead, loader, 1))
        await next_turn()
        gone.cancel()
        with pytest.raises(asyncio.CancelledError):
            await gone
        assert await waiting_through(inline, loader, 2) == 20
        assert await loader.load(1) == 10
        assert calls == [[1, 2]]

    async def test_a_call_its_gone_waiter_left_unserved_runs_on_a_live_route(
        self,
    ) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls), max_batch=2, window=3600)
        open_request()
        reached = asyncio.Event()
        reject = asyncio.Event()
        runner = rejecting_runner(reached, reject)
        gone = asyncio.create_task(waiting_through(runner, loader, 1))
        await next_turn()
        live = asyncio.create_task(waiting_through(inline, loader, 2))
        await reached.wait()
        gone.cancel()
        with pytest.raises(asyncio.CancelledError):
            await gone
        reject.set()
        assert await asyncio.wait_for(live, WAIT) == 20
        assert await loader.load(1) == 10
        assert calls == [[1, 2]]

    async def test_a_call_no_live_waiter_can_carry_waits_for_the_next_waiter(
        self,
    ) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls), max_batch=1, window=3600)
        scope = open_request()
        reached = asyncio.Event()
        reject = asyncio.Event()
        runner = rejecting_runner(reached, reject)
        gone = asyncio.create_task(waiting_through(runner, loader, 1))
        await reached.wait()
        hub = scope._tree.slots[_HUB].hub
        gone.cancel()
        with pytest.raises(asyncio.CancelledError):
            await gone
        reject.set()
        await polled(lambda: not hub._drivers)
        assert calls == []
        assert await waiting_through(inline, loader, 1) == 10
        assert calls == [[1]]


class TestKeys:
    """A key is hashed by its caller, so a bad one fails there and nothing hangs."""

    async def test_an_unhashable_key_fails_its_caller_at_once(self) -> None:
        loader = Loader(recording([]))
        open_request()
        with pytest.raises(TypeError, match="unhashable"):
            await loader.load([1])
        failed = await asyncio.to_thread(
            copy_context().run, outcome, partial(loader.load_sync, [1])
        )
        assert isinstance(failed, TypeError)

    async def test_a_key_failing_on_the_loop_still_answers_its_admission(self) -> None:
        """A collision compares keys on the loop, which a thread's hash cannot catch."""
        loader = Loader(recording([]), window=3600)
        error = BackendDownError()
        scope = open_request()
        hub = _hub(scope, asyncio.get_running_loop())
        hub.enter(loader, Clash())
        admitted: Future[object] = Future()
        hub.admit(loader, Clash(error), admitted)
        await scope.close()
        assert admitted.exception(0) is error

    async def test_an_interrupt_on_the_loop_answers_the_admission_and_goes_on(
        self,
    ) -> None:
        loader = Loader(recording([]), window=3600)
        error = HaltError()
        scope = open_request()
        hub = _hub(scope, asyncio.get_running_loop())
        hub.enter(loader, Clash())
        admitted: Future[object] = Future()
        with pytest.raises(HaltError):
            hub.admit(loader, Clash(error), admitted)
        await scope.close()
        assert admitted.exception(0) is error


class TestThreads:
    """A thread joins the open batch and runs it itself when no one has started it."""

    async def test_a_waiting_thread_runs_an_unstarted_batch_itself(self) -> None:
        ran_on: list[int] = []

        def fetch(keys):
            ran_on.append(threading.get_ident())
            return {key: key * 10 for key in keys}

        loader = Loader(fetch, max_batch=1, window=3600)

        def job() -> tuple[int, object, object]:
            return threading.get_ident(), loader.load_sync(5), loader.load_sync(5)

        scope = open_request(runner=stuck_runner(asyncio.Event()))
        with ThreadPoolExecutor(1) as pool:
            [(ident, value, again)] = await asyncio.wait_for(
                asyncio.gather(*on_threads(pool, job)), WAIT
            )
        await scope.close()
        assert (value, again) == (50, 50)
        assert ran_on == [ident]

    async def test_racing_threads_run_a_batch_exactly_once(self) -> None:
        count = 8
        runners: list[int] = []

        def fetch(keys):
            runners.append(threading.get_ident())
            return {key: key * 10 for key in keys}

        loader = Loader(fetch, max_batch=count, window=3600)
        open_request(runner=on_thread)
        loads = (partial(loader.load_sync, key) for key in range(count))
        with ThreadPoolExecutor(count) as pool:
            found = await asyncio.gather(*on_threads(pool, *loads))
        assert found == [key * 10 for key in range(count)]
        assert len(runners) == 1

    async def test_a_hub_made_while_waiting_for_the_lock_is_the_one_returned(
        self,
    ) -> None:
        scope = open_request()
        loop = asyncio.get_running_loop()
        race = LostRace(scope, loop)
        race.state._lock = race
        hub = _hub(scope, loop)
        await scope.close()
        assert hub is race.winner
        assert race.state.hub is hub

    async def test_an_interrupt_in_a_stolen_batch_reaches_every_waiter(self) -> None:
        def fetch(keys):
            raise HaltError

        loader = Loader(fetch, max_batch=2, window=3600)
        reached = asyncio.Event()
        scope = open_request(runner=stuck_runner(reached))
        waiter = asyncio.create_task(loader.load(1))
        with ThreadPoolExecutor(1) as pool:
            [stolen] = await asyncio.gather(
                *on_threads(pool, partial(loader.load_sync, 2)), return_exceptions=True
            )
        with pytest.raises(HaltError):
            await waiter
        await reached.wait()
        await scope.close()
        assert isinstance(stolen, HaltError)

    async def test_a_thread_waits_for_an_async_batch_the_loop_runs(self) -> None:
        started = threading.Event()
        release = threading.Event()
        ran_on: list[int] = []

        async def fetch(keys):
            ran_on.append(threading.get_ident())
            started.set()
            await asyncio.to_thread(release.wait, WAIT)
            return {key: key * 10 for key in keys}

        loader = Loader(fetch, max_batch=1)
        open_request()
        threaded = asyncio.create_task(
            asyncio.to_thread(copy_context().run, loader.load_sync, 1)
        )
        assert await asyncio.to_thread(started.wait, WAIT)
        joined = asyncio.create_task(loader.load(1))
        await next_turn()
        assert not threaded.done()
        release.set()
        found = await asyncio.wait_for(asyncio.gather(threaded, joined), WAIT)
        assert found == [10, 10]
        assert ran_on == [threading.get_ident()]

    async def test_a_load_on_the_loop_of_another_thread_waits_as_a_thread(self) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls))

        async def elsewhere():
            return await loader.load(2)

        open_request(opened=True)
        found = await asyncio.to_thread(copy_context().run, asyncio.run, elsewhere())
        assert found == 20
        assert calls == [[2]]

    def test_a_scope_with_no_loop_loads_alone(self) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls))

        def job() -> tuple[object, object]:
            request_memo.set(RequestMemo(RequestScope()))
            return loader.load_sync(3), loader.load_sync(3)

        assert copy_context().run(job) == (30, 30)
        assert calls == [[3], [3]]

    async def test_load_sync_refuses_an_event_loop_thread(self) -> None:
        with pytest.raises(RuntimeError, match="Await load"):
            Loader(recording([])).load_sync(1)


class TestRequestThread:
    """A sync batch runs on a thread that waits on it or on the request thread."""

    def test_a_sync_batch_runs_on_the_request_thread_that_waits(self) -> None:
        ran_on: list[int] = []

        def fetch(keys):
            ran_on.append(threading.get_ident())
            return {key: key for key in keys}

        loader = Loader(fetch)

        async def work():
            scoped()
            load = partial(loader.load_sync, 4)
            return await sync_to_async(load, thread_sensitive=True)()

        assert copy_context().run(drive, work) == 4
        assert ran_on == [threading.get_ident()]

    async def test_a_load_on_another_loop_hops_to_the_loop_of_the_request(self) -> None:
        calls: list[list[object]] = []
        loader = Loader(recording(calls))
        loop = background_loop.get()
        scope = RequestScope(loop=loop)
        request_memo.set(RequestMemo(scope))
        assert await loader.load(3) == 30
        assert scope._tree.slots[_HUB].hub.loop is loop
        assert calls == [[3]]

    async def test_a_batch_on_the_loop_of_the_request_reads_its_variables(self) -> None:
        async def batch(keys: Sequence[int]) -> dict[int, str]:
            return dict.fromkeys(keys, marker.get())

        loader = Loader(batch)
        request_memo.set(RequestMemo(RequestScope(loop=background_loop.get())))
        marker.set("request")
        assert await loader.load(3) == "request"

    async def test_async_batches_of_one_hub_share_one_carry_onto_its_loop(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        landings: list[int] = []
        landed = context._landed

        async def counted() -> Context:
            landings.append(threading.get_ident())
            return await landed()

        async def batch(keys: Sequence[int]) -> dict[int, object]:
            return dict.fromkeys(keys, getattr(request_local, "value", None))

        monkeypatch.setattr(context, "_landed", counted)
        loader = Loader(batch)
        request_memo.set(RequestMemo(RequestScope(loop=background_loop.get())))
        request_local.value = "set"
        assert [await loader.load(3), await loader.load(4)] == ["set", "set"]
        assert len(landings) == 1

    async def test_a_batch_on_the_loop_of_the_request_reads_its_language(self) -> None:
        async def batch(keys: Sequence[int]) -> dict[int, str]:
            return dict.fromkeys(keys, translation.get_language())

        loader = Loader(batch)
        request_memo.set(RequestMemo(RequestScope(loop=background_loop.get())))
        with translation.override("de"):
            assert await loader.load(3) == "de"

    async def test_a_batch_on_the_loop_of_the_request_reads_a_local_of_the_request(
        self,
    ) -> None:
        async def batch(keys: Sequence[int]) -> dict[int, object]:
            return dict.fromkeys(keys, getattr(request_local, "value", None))

        loader = Loader(batch)
        request_memo.set(RequestMemo(RequestScope(loop=background_loop.get())))
        request_local.value = "set"
        assert await loader.load(3) == "set"

    async def test_a_sync_batch_a_waiting_thread_runs_reads_the_language(self) -> None:
        def fetch(keys: Sequence[int]) -> dict[int, str]:
            return dict.fromkeys(keys, translation.get_language())

        with translation.override("de"):
            assert await _load_on_a_pool(Loader(fetch)) == "de"

    async def test_a_sync_batch_a_waiting_thread_runs_reads_a_local_of_the_request(
        self,
    ) -> None:
        def fetch(keys: Sequence[int]) -> dict[int, object]:
            return dict.fromkeys(keys, getattr(request_local, "value", None))

        request_local.value = "set"
        assert await _load_on_a_pool(Loader(fetch)) == "set"

    async def test_a_sync_batch_a_loop_task_awaits_reads_the_request_with_no_hop(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        begun: list[object] = []
        begin = context._begin

        def counted_begin(*args) -> None:
            begun.append(args)
            begin(*args)

        def fetch(keys: Sequence[int]) -> dict[int, object]:
            seen = (getattr(request_local, "value", None), translation.get_language())
            return dict.fromkeys(keys, seen)

        monkeypatch.setattr(context, "_begin", counted_begin)
        loader = Loader(fetch)
        request_local.value = "set"
        with translation.override("de"):
            scoped()
            found = await asyncio.gather(loader.load(1), loader.load(2))
        assert found == [("set", "de"), ("set", "de")]
        assert begun == []

    async def test_a_sync_batch_a_loop_task_awaits_runs_on_the_view_thread(
        self,
    ) -> None:
        ran_on: list[int] = []

        def fetch(keys):
            ran_on.append(threading.get_ident())
            return {key: key * 10 for key in keys}

        loader = Loader(fetch, max_batch=2, window=3600)

        def job() -> tuple[int, object]:
            return threading.get_ident(), loader.load_sync(2)

        async with ThreadSensitiveContext():
            scope = open_request(opened=True)
            waiter = asyncio.create_task(loader.load(1))
            await next_turn()
            threaded = sync_to_async(job, thread_sensitive=True)()
            try:
                (view, value), first = await asyncio.wait_for(
                    asyncio.gather(threaded, waiter), WAIT
                )
            finally:
                await scope.close()
        assert (value, first) == (20, 10)
        assert ran_on == [view]

    def test_a_later_drive_loads_after_the_drive_that_opened_the_batches(self) -> None:
        ran_on: list[int] = []

        def fetch(keys):
            ran_on.append(threading.get_ident())
            return {key: key * 10 for key in keys}

        loader = Loader(fetch)

        def view() -> tuple[object, object]:
            request_memo.set(RequestMemo(RequestScope()))
            return drive(lambda: loader.load(1)), drive(lambda: loader.load(2))

        assert copy_context().run(view) == (10, 20)
        assert ran_on == [threading.get_ident()] * 2

    async def test_threads_waiting_on_one_async_batch_share_its_one_call(self) -> None:
        calls: list[list[object]] = []

        async def fetch(keys):
            calls.append(sorted(keys))
            await asyncio.sleep(0)
            return {key: key * 10 for key in keys}

        loader = Loader(fetch, max_batch=3, window=3600)
        scope = open_request()
        waiter = asyncio.create_task(loader.load(1))
        await next_turn()
        with ThreadPoolExecutor(2) as pool:
            threaded = on_threads(
                pool, partial(loader.load_sync, 2), partial(loader.load_sync, 3)
            )
            try:
                found = await asyncio.wait_for(asyncio.gather(waiter, *threaded), WAIT)
            finally:
                await scope.close()
        assert found == [10, 20, 30]
        assert calls == [[1, 2, 3]]


class TestScopeLifetime:
    """Closing the scope fails every key no batch answered and wakes each waiter."""

    def test_a_call_failing_after_the_scope_closed_reports_nothing(self) -> None:
        reported: list[dict[str, object]] = []
        loader = Loader(recording([]), max_batch=1)

        async def scenario():
            loop = asyncio.get_running_loop()
            loop.set_exception_handler(lambda _, context: reported.append(context))
            reached = asyncio.Event()
            release = asyncio.Event()
            scope = open_request(runner=unstoppable_runner(reached, release))
            waiter = asyncio.create_task(loader.load(1))
            await reached.wait()
            await scope.close()
            running = drain_loaders(scope)
            release.set()
            outcomes = await asyncio.gather(*running, waiter, return_exceptions=True)
            await next_turn()
            return outcomes

        *calls, waited = asyncio.run(scenario())
        assert any(isinstance(outcome, BackendDownError) for outcome in calls)
        assert isinstance(waited, RuntimeError)
        assert reported == []

    async def test_closing_the_scope_fails_the_keys_of_a_batch_no_one_started(
        self,
    ) -> None:
        reached = asyncio.Event()
        scope = open_request(runner=stuck_runner(reached))
        loader = Loader(recording([]), max_batch=1)
        waiter = asyncio.create_task(loader.load(1))
        await reached.wait()
        await scope.close()
        with pytest.raises(RuntimeError, match=CLOSED):
            await waiter

    async def test_closing_the_scope_fails_a_running_async_batch_then_cancels_it(
        self,
    ) -> None:
        cancelled: list[bool] = []
        scope = open_request()
        started = asyncio.Event()

        async def fetch(keys):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.append(True)
                raise

        waiter = asyncio.create_task(Loader(fetch, max_batch=1).load(1))
        await started.wait()
        await scope.close()
        with pytest.raises(RuntimeError, match=CLOSED):
            await waiter
        await until_loop(lambda: cancelled == [True])

    @pytest.mark.parametrize("kind", ["sync", "async"])
    async def test_closing_the_scope_wakes_a_thread_waiting_for_the_window(
        self, kind: str
    ) -> None:
        async def fetch(keys):
            return dict.fromkeys(keys)

        batch = recording([]) if kind == "sync" else fetch
        loader = Loader(batch, window=3600)
        scope = open_request()
        waiting = asyncio.create_task(
            asyncio.to_thread(copy_context().run, outcome, partial(loader.load_sync, 1))
        )
        await polled(
            lambda: (
                bool(scope._tree.slots)
                and scope._tree.slots[_HUB].hub is not None
                and scope._tree.slots[_HUB].hub.cached(loader, 1) is not None
            )
        )
        await scope.close()
        failed = await waiting
        assert isinstance(failed, RuntimeError)
        assert CLOSED in str(failed)

    async def test_closing_the_scope_takes_an_open_batch_before_its_window_ends(
        self,
    ) -> None:
        loader = Loader(recording([]), window=3600)
        scope = open_request()
        waiter = asyncio.create_task(loader.load(1))
        await polled(lambda: bool(scope._tree.slots))
        batch = scope._tree.slots[_HUB].hub.cached(loader, 1).batch
        taken: list[bool] = []
        batch.closed.add_done_callback(lambda _: taken.append(batch.task.claimed))
        await scope.close()
        with pytest.raises(RuntimeError, match=CLOSED):
            await waiter
        assert taken == [True]

    async def test_closing_the_scope_wakes_a_thread_waiting_on_a_running_batch(
        self,
    ) -> None:
        started = threading.Event()

        async def fetch(keys):
            started.set()
            await asyncio.Event().wait()

        loader = Loader(fetch, max_batch=1)
        scope = open_request()
        waiting = asyncio.create_task(
            asyncio.to_thread(copy_context().run, outcome, partial(loader.load_sync, 1))
        )
        await asyncio.to_thread(started.wait, 5)
        await scope.close()
        failed = await waiting
        assert isinstance(failed, RuntimeError)
        assert CLOSED in str(failed)

    async def test_closing_the_scope_lets_a_thread_finish_the_sync_batch_it_runs(
        self,
    ) -> None:
        started = threading.Event()
        release = threading.Event()

        def fetch(keys):
            started.set()
            release.wait(WAIT)
            return {key: key * 10 for key in keys}

        loader = Loader(fetch, max_batch=1)
        scope = open_request(runner=stuck_runner(asyncio.Event()))
        waiting = asyncio.create_task(
            asyncio.to_thread(copy_context().run, loader.load_sync, 1)
        )
        assert await asyncio.to_thread(started.wait, WAIT)
        await scope.close()
        release.set()
        assert await waiting == 10

    async def test_an_admission_the_loop_has_not_reached_fails_on_close(self) -> None:
        loader = Loader(recording([]))
        scope = open_request()
        hub = _hub(scope, asyncio.get_running_loop())
        admitted = hub.admission(loader, 1)
        await scope.close()
        await next_turn()
        error = admitted.exception(0)
        assert isinstance(error, RuntimeError)
        assert CLOSED in str(error)
        assert hub.cached(loader, 1) is None

    async def test_a_closed_scope_answers_its_loaded_keys_and_refuses_new_ones(
        self,
    ) -> None:
        loader = Loader(recording([]))
        scope = open_request(runner=inline)
        assert await loader.load(1) == 10
        await scope.close()
        late = await asyncio.to_thread(
            copy_context().run, outcome, partial(loader.load_sync, 2)
        )
        with pytest.raises(RuntimeError, match=CLOSED):
            await loader.load(3)
        assert await loader.load(1) == 10
        assert isinstance(late, RuntimeError)

    async def test_a_thread_reaching_a_closed_scope_first_is_refused(self) -> None:
        loader = Loader(recording([]))
        scope = open_request()
        await scope.close()
        failed = await asyncio.to_thread(
            copy_context().run, outcome, partial(loader.load_sync, 1)
        )
        assert isinstance(failed, RuntimeError)
        assert CLOSED in str(failed)


class TestAsyncBatches:
    """An async batch function runs on the loop and every thread-sensitive hop is refused."""

    async def test_a_hop_fails_every_waiter_of_the_batch_with_the_refusal(self) -> None:
        async def fetch(keys):
            ident = await sync_to_async(threading.get_ident, thread_sensitive=True)()
            return dict.fromkeys(keys, ident)

        loader = Loader(fetch, max_batch=3, window=3600)
        async with ThreadSensitiveContext():
            scope = scoped()
            waiters = [asyncio.create_task(loader.load(key)) for key in (1, 2)]
            await next_turn()
            threaded = sync_to_async(
                partial(outcome, partial(loader.load_sync, 3)), thread_sensitive=True
            )()
            try:
                first, second, third = await asyncio.wait_for(
                    asyncio.gather(*waiters, threaded, return_exceptions=True), WAIT
                )
            finally:
                await scope.close()
        assert isinstance(first, RuntimeError)
        assert second is first
        assert third is first
        assert '"fetch"' in str(first)
        assert "cannot use the Django ORM" in str(first)
        assert "as a plain def" in str(first)

    def test_a_request_thread_waiting_in_a_drive_gets_the_refusal(self) -> None:
        async def fetch(keys):
            await sync_to_async(threading.get_ident, thread_sensitive=True)()

        loader = Loader(fetch)

        async def work():
            scoped()
            load = partial(outcome, partial(loader.load_sync, 1))
            return await sync_to_async(load, thread_sensitive=True)()

        refused = copy_context().run(drive, work)
        assert isinstance(refused, RuntimeError)
        assert "cannot use the Django ORM" in str(refused)

    async def test_threads_it_starts_itself_stay_allowed(self) -> None:
        async def fetch(keys):
            plain = await sync_to_async(threading.get_ident, thread_sensitive=False)()
            pooled = await asyncio.to_thread(threading.get_ident)
            return dict.fromkeys(keys, (plain, pooled))

        loader = Loader(fetch)
        open_request()
        plain, pooled = await asyncio.wait_for(loader.load(1), WAIT)
        assert threading.get_ident() not in (plain, pooled)

    async def test_waiting_on_a_sync_loader_is_refused_and_an_async_one_allowed(
        self,
    ) -> None:
        nested_calls: list[list[object]] = []
        plain = Loader(recording([]))

        async def doubled(keys):
            nested_calls.append(list(keys))
            return {key: key * 2 for key in keys}

        nested = Loader(doubled)

        async def fetch(keys):
            return {key: await nested.load(key) + await plain.load(key) for key in keys}

        loader = Loader(fetch)
        open_request(runner=inline)
        with pytest.raises(RuntimeError, match="cannot use the Django ORM"):
            await asyncio.wait_for(loader.load(1), WAIT)
        assert nested_calls == [[1]]

    def test_a_load_outside_a_request_refuses_a_hop_as_well(self) -> None:
        async def fetch(keys):
            await sync_to_async(threading.get_ident, thread_sensitive=True)()

        loader = Loader(fetch)
        with pytest.raises(RuntimeError, match="cannot use the Django ORM"):
            loader.load_sync(1)

    def test_the_refusal_reads_as_a_quit_executor_to_asgiref(self) -> None:
        async def fetch(keys):
            return dict.fromkeys(keys)

        assert isinstance(Loader(fetch).refusal, QuitParentExecutor)
        assert Loader(recording([])).refusal is None


class TestCycles:
    """A wait that only its own batch call could answer raises instead of hanging."""

    async def test_a_sync_batch_loading_a_key_of_its_own_batch_fails_the_batch(
        self,
    ) -> None:
        def fetch(keys):
            return {key: loader.load_sync(keys[-1]) for key in keys}

        loader = Loader(fetch, max_batch=2, window=3600)
        open_request(runner=on_thread)
        first, second = await asyncio.wait_for(
            asyncio.gather(loader.load(1), loader.load(2), return_exceptions=True), WAIT
        )
        assert isinstance(first, DependencyCycleError)
        assert second is first
        assert str(first) == "Circular dependency: fetch -> fetch[2]"

    async def test_a_sync_batch_may_load_through_another_loader(self) -> None:
        inner = Loader(recording([]))

        def fetch(keys):
            return {key: inner.load_sync(key) + 1 for key in keys}

        loader = Loader(fetch)

        def job() -> object:
            return loader.load_sync(3)

        open_request()
        found = await asyncio.wait_for(asyncio.to_thread(copy_context().run, job), WAIT)
        assert found == 31

    async def test_a_wait_on_a_batch_an_outer_frame_runs_raises(self) -> None:
        """A fresh context lists no batch, so only the thread knows it runs one."""

        def fetch(keys):
            fresh = Context()
            fresh.run(request_memo.set, request_memo.get())
            load = partial(cycle_of, partial(loader.load_sync, keys[0]))
            return dict.fromkeys(keys, fresh.run(load))

        loader = Loader(fetch)
        open_request()
        found = await asyncio.wait_for(
            asyncio.to_thread(copy_context().run, loader.load_sync, 5), WAIT
        )
        assert isinstance(found, DependencyCycleError)
        assert str(found) == "Circular dependency: fetch -> fetch[5]"

    async def test_an_async_batch_awaiting_its_own_key_fails_the_batch(self) -> None:
        async def fetch(keys):
            return {key: await loader.load(keys[-1]) for key in keys}

        loader = Loader(fetch, max_batch=2, window=3600)
        open_request()
        first, second = await asyncio.wait_for(
            asyncio.gather(loader.load(1), loader.load(2), return_exceptions=True), WAIT
        )
        assert isinstance(first, DependencyCycleError)
        assert second is first
        assert str(first) == "Circular dependency: fetch -> fetch[2]"


class TestRequestContext:
    """`open_loaders` hands the batches of a request the context they run in."""

    async def test_batches_run_in_the_adopted_context_not_the_first_loader(
        self,
    ) -> None:
        seen: list[str] = []

        def fetch(keys):
            seen.append(marker.get())
            return dict.fromkeys(keys)

        loader = Loader(fetch)

        async def job(key: int):
            marker.set("job")
            return await loader.load(key)

        scope = open_request(runner=inline)
        await asyncio.wait_for(asyncio.create_task(job(1)), WAIT)
        request = copy_context()
        request.run(marker.set, "request")
        open_loaders(scope, ContextSnapshot(request))
        await asyncio.wait_for(asyncio.create_task(job(2)), WAIT)
        assert seen == ["job", "request"]

    async def test_a_batch_on_a_thread_reuses_the_copy_the_snapshot_kept_there(
        self,
    ) -> None:
        seen: list[str] = []

        def fetch(keys):
            seen.append(marker.get())
            return dict.fromkeys(keys, 1)

        loader = Loader(fetch)
        scope = open_request()
        snapshot = ContextSnapshot(copy_context())
        open_loaders(scope, snapshot)

        def job() -> object:
            kept = copy_context()
            kept.run(marker.set, "kept")
            snapshot.keep(kept)
            return loader.load_sync(1)

        assert await asyncio.wait_for(asyncio.to_thread(job), WAIT) == 1
        assert seen == ["kept"]

    def test_a_scope_with_no_loop_has_no_batches_to_open(self) -> None:
        scope = RequestScope()
        open_loaders(scope, ContextSnapshot(copy_context()))
        assert scope._tree.slots == {}


class TestDrain:
    """`drain_loaders` closes the open batches and returns the sync calls still running."""

    async def test_it_returns_the_call_of_a_batch_it_closed_until_that_call_returns(
        self,
    ) -> None:
        started = threading.Event()
        release = threading.Event()

        def fetch(keys):
            started.set()
            release.wait(WAIT)
            return {key: key * 10 for key in keys}

        loader = Loader(fetch, window=3600)
        scope = open_request(runner=on_thread)
        waiter = asyncio.create_task(loader.load(1))
        await next_turn()
        assert len(drain_loaders(scope)) == 1
        assert await asyncio.to_thread(started.wait, WAIT)
        waiter.cancel()
        await scope.close()
        await next_turn()
        running = drain_loaders(scope)
        assert running
        release.set()
        await asyncio.wait_for(asyncio.gather(*running, return_exceptions=True), WAIT)
        assert drain_loaders(scope) == set()

    async def test_a_scope_of_no_loop_or_of_another_loop_drains_nothing(self) -> None:
        async def elsewhere(scope: RequestScope):
            return drain_loaders(scope)

        def unbound() -> set[object]:
            return drain_loaders(RequestScope())

        scope = open_request()
        assert await asyncio.to_thread(asyncio.run, elsewhere(scope)) == set()
        assert await asyncio.to_thread(unbound) == set()


class TestUnscoped:
    """Outside a request each load calls the batch function with its key alone."""

    def test_each_load_calls_the_batch_with_its_key_alone(self) -> None:
        calls: list[list[object]] = []

        async def fetch(keys):
            calls.append(["async", *keys])
            return [key + 1 for key in keys]

        plain = Loader(recording(calls))
        awaiting = Loader(fetch)
        assert plain.load_sync(4) == 40
        assert plain.load_sync(4) == 40
        assert awaiting.load_sync(5) == 6

        async def scenario():
            return await plain.load(6), await awaiting.load(7)

        assert asyncio.run(scenario()) == (60, 8)
        assert calls == [[4], [4], ["async", 5], [6], ["async", 7]]


@pytest.fixture()
def view_groups() -> list[Group]:
    return [Group.objects.create(name=f"view {index}") for index in range(4)]


class TestRows:
    """The built-in row loader reads a batch of primary keys in one query."""

    def test_the_loader_of_a_model_is_shared(self) -> None:
        assert rows(Group) is rows(Group)

    def test_the_row_loaders_batch_through_a_sync_function(self) -> None:
        assert not rows(Group).awaits
        assert not visible_rows(Group).awaits

    @pytest.mark.django_db(transaction=True)
    async def test_an_async_consumer_reads_its_rows_on_the_view_thread(
        self, view_groups
    ) -> None:
        idents: list[int] = []

        def where(execute, sql, params, many, context):
            idents.append(threading.get_ident())
            return execute(sql, params, many, context)

        def watch(*, on: bool) -> int:
            if on:
                connection.execute_wrappers.append(where)
            else:
                connection.execute_wrappers.remove(where)
            return threading.get_ident()

        async with ThreadSensitiveContext():
            view = await sync_to_async(watch)(on=True)
            scope = scoped()
            try:
                found = await asyncio.wait_for(
                    asyncio.gather(*(rows(Group).load(g.pk) for g in view_groups)), WAIT
                )
            finally:
                await scope.close()
                await sync_to_async(watch)(on=False)
                await sync_to_async(close_connections)()
        assert found == view_groups
        assert idents == [view]

    @pytest.mark.django_db()
    def test_a_batch_of_keys_is_one_query_and_a_row_is_cached(
        self, django_assert_num_queries
    ) -> None:
        groups = [Group.objects.create(name=f"group {index}") for index in range(5)]
        loader = rows(Group)

        async def scenario():
            scope = scoped()
            found = await asyncio.gather(*(loader.load(group.pk) for group in groups))
            again = await loader.load(str(groups[0].pk))
            await scope.close()
            return found, again

        with django_assert_num_queries(1):
            found, again = copy_context().run(async_to_sync(scenario))
        assert found == groups
        assert again is found[0]

    @pytest.mark.django_db()
    def test_a_key_is_read_as_the_primary_key_field_reads_it(self) -> None:
        group = Group.objects.create(name="text key")
        assert rows(Group).load_sync(str(group.pk)) == group
        with pytest.raises(MissingKeyError):
            rows(Group).load_sync(group.pk + 1)


class TestDeadline:
    """A thread waiting on a key past the deadline of its wait raises, not blocks."""

    async def test_a_wait_on_an_open_batch_past_its_deadline_raises(self) -> None:
        loader = Loader(recording([]), max_batch=10, window=3600)

        def job() -> object:
            with deadline(time.monotonic() + QUIET):
                return outcome_of(partial(loader.load_sync, 1))

        scope = open_request()
        with ThreadPoolExecutor(1) as pool:
            [result] = await asyncio.gather(*on_threads(pool, job))
        await scope.close()
        assert isinstance(result, TimeoutError)

    async def test_a_cancelled_admission_is_skipped_and_spared_by_the_close(
        self,
    ) -> None:
        loader = Loader(recording([]))
        scope = open_request()
        hub = _hub(scope, asyncio.get_running_loop())
        admitted = hub.admission(loader, 1)
        admitted.cancel()
        await next_turn()
        pending = hub.admission(loader, 2)
        pending.cancel()
        hub.shut_down()
        assert hub.cached(loader, 1) is None
        assert admitted.cancelled()
        assert pending.cancelled()

    async def test_an_admission_cancelled_while_it_enters_keeps_its_cancel(
        self,
    ) -> None:
        loader = Loader(recording([]))
        scope = open_request()
        hub = _hub(scope, asyncio.get_running_loop())
        entered = type(hub).enter
        found: list[Future[object]] = []

        def cancelling(self, owner, key):
            found[-1].cancel()
            if key == 2:
                raise RuntimeError(key)
            return entered(self, owner, key)

        with patch.object(type(hub), "enter", cancelling):
            for key in (1, 2):
                found.append(Future())
                hub.admit(loader, key, found[-1])
        assert [future.cancelled() for future in found] == [True, True]


class TestBatchSignals:
    """A batch call announces its keys as it starts and its time as it ends."""

    async def _run(self, loader: Loader[int, object]) -> object:
        open_request(runner=inline)
        with suppress(HaltError):
            return await loader.load(3)
        return None

    async def test_a_sync_batch_reports_its_keys_and_seconds(self) -> None:
        started = Mock()
        finished = Mock()
        loader = Loader(recording([]))
        batch_started.connect(started, sender=Loader)
        batch_finished.connect(finished, sender=Loader)
        try:
            assert await self._run(loader) == 30
        finally:
            batch_started.disconnect(started, sender=Loader)
            batch_finished.disconnect(finished, sender=Loader)
        assert started.call_args.kwargs["keys"] == 1
        assert started.call_args.kwargs["loader"] is loader
        reported = finished.call_args.kwargs
        assert (reported["keys"], reported["error"]) == (1, None)
        assert reported["duration"] >= 0

    async def test_a_failing_async_batch_reports_its_error(self) -> None:
        finished = Mock()

        async def fetch(keys):
            raise HaltError

        loader = Loader(fetch)
        batch_finished.connect(finished, sender=Loader)
        try:
            await self._run(loader)
        finally:
            batch_finished.disconnect(finished, sender=Loader)
        assert isinstance(finished.call_args.kwargs["error"], HaltError)

    async def test_a_failing_sync_batch_reports_its_error_to_a_start_listener(
        self,
    ) -> None:
        started = Mock()

        def fetch(keys):
            raise HaltError

        loader = Loader(fetch)
        batch_started.connect(started, sender=Loader)
        try:
            await self._run(loader)
        finally:
            batch_started.disconnect(started, sender=Loader)
        assert started.call_args.kwargs["keys"] == 1

    async def test_an_async_batch_reports_to_a_start_listener(self) -> None:
        started = Mock()

        async def fetch(keys):
            return list(keys)

        loader = Loader(fetch)
        batch_started.connect(started, sender=Loader)
        try:
            assert await self._run(loader) == 3
        finally:
            batch_started.disconnect(started, sender=Loader)
        started.assert_called_once()
