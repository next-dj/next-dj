import asyncio
import contextlib
import contextvars
import logging
import threading
from collections.abc import Callable, Coroutine, Sequence
from typing import Any

import pytest
from asgiref.local import Local
from asgiref.sync import ThreadSensitiveContext, sync_to_async
from django.dispatch import Signal

from next.boundaries.failures import ErrorKind
from next.bridge import context, drive
from next.defer import Admit
from next.defer.coordinator import Coordinator, RequestPermits
from next.defer.coordinator.drivers import base, loop
from next.defer.coordinator.machine import Machine
from next.defer.coordinator.orphans import orphans
from next.defer.markers import Lane, LaneChoice, LaneFacts, PoolVerdict, Rendered
from next.defer.signals import boundary_jobs_cut, boundary_jobs_hung
from next.deps import Loader
from next.deps.runner import batch_scope
from next.deps.scope import RequestScope
from next.ports import Timer
from next.testing import ManualClock
from tests.defer.coordinator.drivers.doubles import (
    ASGI,
    ATOMIC_ASGI,
    RUNNING_TIMEOUT,
    WAIT,
    AwaitedPermits,
    ExpiringPermits,
    FailingAdmission,
    FullPool,
    HeldPool,
    LingeringPermits,
    RefusingPermits,
    ScriptedAdmission,
    StartedPool,
    advancing_body,
    batches_of,
    consume_stream,
    coordinator_over,
    gated_body,
    html_of,
    ident_body,
    install,
    items_of,
    left_tasks,
    listening,
    loading_body,
    loop_turns,
    meeting_body,
    new_session,
    queue_job,
    queue_timeout,
    ready_body,
    recorded_fetch,
    view_session,
    waking_body,
)
from tests.support.logs import messages
from tests.support.waits import until_loop


view_local = Local()


def local_body() -> Rendered:
    return Rendered(str(getattr(view_local, "value", None)), "")


EARLY = 0.2


class EarlyClock(ManualClock):
    """A clock running its first loop timer `EARLY` ahead, as a loop may."""

    def __init__(self) -> None:
        """Stand at zero, the first timer still to run early."""
        super().__init__()
        self.early = True

    def call_at[*Ts](
        self,
        loop: asyncio.AbstractEventLoop,
        at: float,
        callback: Callable[[*Ts], object],
        *args: *Ts,
    ) -> Timer:
        shift, self.early = (EARLY if self.early else 0.0), False
        return super().call_at(loop, at - shift, callback, *args)


class TestAsyncDriver:
    """Tests for ``Coordinator.arun`` on a server loop."""

    async def test_request_lane_jobs_land_on_the_view_thread_in_one_hop(
        self, pools, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        hops: list[object] = []

        def counted(
            func: Callable[..., object],
            *,
            thread_sensitive: bool,
            context: contextvars.Context | None = None,
        ) -> Callable[..., Coroutine[Any, Any, object]]:
            hops.append(func)
            return sync_to_async(
                func, thread_sensitive=thread_sensitive, context=context
            )

        monkeypatch.setattr(loop, "sync_to_async", counted)
        executor = pools()
        coordinator = coordinator_over(executor)
        batches, view = await consume_stream(
            coordinator, ATOMIC_ASGI, ident_body, ident_body, ident_body
        )
        items = items_of(batches)
        assert {html_of(item) for item in items.values()} == {str(view)}
        assert len(hops) == 1
        assert executor.submitted == 0

    @pytest.mark.parametrize(
        "facts",
        [pytest.param(ATOMIC_ASGI, id="request"), pytest.param(ASGI, id="pool")],
    )
    async def test_jobs_read_a_local_of_the_view(self, pools, facts: LaneFacts) -> None:
        async with ThreadSensitiveContext():
            view_local.value = "set"
            session = new_session(facts=facts)
            queue_job(session, local_body)
            queue_job(session, local_body)
            coordinator = coordinator_over(pools())
            batches = [batch async for batch in coordinator.arun(session)]
        assert [html_of(item) for item in items_of(batches).values()] == ["set", "set"]

    async def test_a_request_lane_job_is_carried_by_the_hop_that_runs_it(
        self, pools, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        carries: list[object] = []

        def refuse(*args: object) -> None:
            carries.append(args)
            msg = "carried by a hop of its own"
            raise AssertionError(msg)

        monkeypatch.setattr(context, "_begin", refuse)
        async with ThreadSensitiveContext():
            view_local.value = "set"
            session = new_session(facts=ATOMIC_ASGI)
            queue_job(session, local_body)
            coordinator = coordinator_over(pools())
            batches = [batch async for batch in coordinator.arun(session)]
        assert [html_of(item) for item in items_of(batches).values()] == ["set"]
        assert carries == []

    async def test_a_pool_job_is_carried_by_the_dispatch_that_queues_it(
        self, pools, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        carries: list[object] = []

        def refuse(*args: object) -> None:
            carries.append(args)
            msg = "carried by a hop of its own"
            raise AssertionError(msg)

        monkeypatch.setattr(context, "_begin", refuse)
        executor = pools()
        async with ThreadSensitiveContext():
            view_local.value = "set"
            session, _ = await sync_to_async(view_session, thread_sensitive=True)(
                ASGI, local_body, local_body
            )
            coordinator = coordinator_over(executor)
            batches = [batch async for batch in coordinator.arun(session)]
        assert [html_of(item) for item in items_of(batches).values()] == ["set", "set"]
        assert executor.submitted == 2
        assert carries == []

    async def test_pool_units_run_in_parallel_off_the_loop(self, pools) -> None:
        executor = pools()
        coordinator = coordinator_over(executor)
        barrier = threading.Barrier(3, timeout=WAIT)
        bodies = [meeting_body(barrier) for _ in range(3)]
        batches, view = await consume_stream(coordinator, ASGI, *bodies)
        assert executor.submitted == 3
        threads = {html_of(item) for item in items_of(batches).values()}
        assert len(threads) == 3
        assert str(view) not in threads

    async def test_an_admitted_request_unit_without_a_permit_goes_to_the_pool(
        self, pools
    ) -> None:
        permits = RequestPermits(1)
        assert permits.take()
        coordinator = coordinator_over(
            pools(), admission=ScriptedAdmission(Admit.REQUEST), permits=permits
        )
        batches, _ = await consume_stream(coordinator, ASGI, ident_body)
        (item,) = items_of(batches).values()
        assert item.timing.lane is Lane.POOL
        assert item.timing.placement == LaneChoice(PoolVerdict.REQUEST_FULL)

    @pytest.mark.parametrize("permits_class", [LingeringPermits, ExpiringPermits])
    async def test_a_forced_unit_waits_for_a_permit_until_its_deadline(
        self, pools, clock, permits_class: type[AwaitedPermits]
    ) -> None:
        permits = permits_class(1)
        assert permits.take()
        coordinator = coordinator_over(pools(), permits=permits)
        async with ThreadSensitiveContext():
            session, _ = await sync_to_async(view_session, thread_sensitive=True)(
                ATOMIC_ASGI, ident_body, deadline=0.2, grace=3600.0
            )
            consuming = asyncio.ensure_future(batches_of(coordinator.arun(session)))
            assert await asyncio.to_thread(permits.waiting.wait, WAIT)
            clock.advance(0.2)
            batches = await consuming
        assert await left_tasks() == []
        (item,) = items_of(batches).values()
        assert item.kind is ErrorKind.TIMEOUT
        permits.release()
        assert permits.take()

    async def test_a_forced_unit_runs_once_a_permit_frees(self, pools) -> None:
        permits = AwaitedPermits(1)
        assert permits.take()
        coordinator = coordinator_over(pools(), permits=permits)
        consuming = asyncio.ensure_future(
            consume_stream(coordinator, ATOMIC_ASGI, ident_body)
        )
        await asyncio.to_thread(permits.waiting.wait, WAIT)
        permits.release()
        batches, view = await consuming
        (item,) = items_of(batches).values()
        assert html_of(item) == str(view)
        assert permits.take()

    async def test_a_batch_without_a_permit_sends_admitted_units_to_the_pool(
        self, pools
    ) -> None:
        permits = AwaitedPermits(1)
        assert permits.take()
        coordinator = coordinator_over(
            pools(), admission=ScriptedAdmission(Admit.REQUEST), permits=permits
        )
        async with ThreadSensitiveContext():
            session, view = await sync_to_async(view_session, thread_sensitive=True)(
                ASGI
            )
            queue_job(session, ident_body)
            queue_job(session, ident_body, parallel=False)
            stream = coordinator.arun(session)
            first = asyncio.ensure_future(anext(stream))
            await asyncio.to_thread(permits.waiting.wait, WAIT)
            permits.release()
            batches = [await first]
            batches.extend([batch async for batch in stream])
        chosen, forced = session.jobs
        items = items_of(batches)
        assert items[chosen.id].timing.placement == LaneChoice(PoolVerdict.REQUEST_FULL)
        assert items[chosen.id].timing.lane is Lane.POOL
        assert html_of(items[forced.id]) == str(view)

    async def test_closing_mid_hop_skips_the_rest_of_the_batch(self, pools) -> None:
        started = threading.Event()
        release = threading.Event()
        ran: list[str] = []

        def first() -> Rendered:
            started.set()
            release.wait(WAIT)
            return Rendered("first", "")

        def second() -> Rendered:
            ran.append("second")
            return Rendered("second", "")

        coordinator = coordinator_over(pools())
        async with ThreadSensitiveContext():
            session, _ = await sync_to_async(view_session, thread_sensitive=True)(
                ATOMIC_ASGI, first, second
            )
            stream = coordinator.arun(session)
            pending = asyncio.ensure_future(anext(stream))
            assert await asyncio.to_thread(started.wait, WAIT)
            pending.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pending
            assert orphans.hung == 1
            release.set()
            await until_loop(lambda: orphans.hung == 0)
        current = asyncio.current_task()
        assert [task for task in asyncio.all_tasks() if task is not current] == []
        assert ran == []
        assert coordinator.finish is not None
        assert coordinator.finish.aborted

    async def test_a_wake_the_loop_fires_early_is_armed_again(self, pools) -> None:
        started, release, done = threading.Event(), threading.Event(), threading.Event()
        gated = gated_body(started, release)

        def body() -> Rendered:
            rendered = gated()
            done.set()
            return rendered

        coordinator = coordinator_over(pools())
        with EarlyClock() as clock:
            async with ThreadSensitiveContext():
                session, _ = await sync_to_async(view_session, thread_sensitive=True)(
                    ATOMIC_ASGI
                )
                queue_job(session, body, timeout=RUNNING_TIMEOUT)
                stream = coordinator.arun(session)
                try:
                    settling = asyncio.ensure_future(anext(stream))
                    await until_loop(lambda: clock.armed == (RUNNING_TIMEOUT - EARLY,))
                    clock.advance(RUNNING_TIMEOUT - EARLY)
                    await until_loop(lambda: clock.armed == (RUNNING_TIMEOUT,))
                    clock.advance(EARLY)
                    settled = await settling
                    returned = done.is_set()
                finally:
                    release.set()
                    await stream.aclose()
        (item,) = settled.items
        assert item.kind is ErrorKind.TIMEOUT
        assert not returned

    async def test_a_cut_hands_a_hung_request_job_to_the_orphans_and_ends(
        self, pools, clock
    ) -> None:
        started, release, done = threading.Event(), threading.Event(), threading.Event()
        gated = advancing_body(clock, 3600.0, started, release)
        coordinator = coordinator_over(pools())
        cut: list[dict[str, object]] = []
        hung: list[dict[str, object]] = []

        def hanging() -> Rendered:
            rendered = gated()
            done.set()
            return rendered

        with listening(boundary_jobs_cut, cut), listening(boundary_jobs_hung, hung):
            async with ThreadSensitiveContext():
                session, _ = await sync_to_async(view_session, thread_sensitive=True)(
                    ASGI
                )
                job = queue_job(session, hanging, parallel=False)
                queue_job(session, waking_body(started))
                batches = [batch async for batch in coordinator.arun(session)]
                ended_while_hung = not done.is_set()
                held = orphans.hung
                release.set()
                await until_loop(lambda: orphans.hung == 0)
        assert ended_while_hung
        assert held == 1
        assert items_of(batches)[job.id].kind is ErrorKind.TIMEOUT
        finish = coordinator.finish
        assert finish is not None
        assert finish.cut
        ((announced,),) = [[entry["jobs"]] for entry in hung]
        assert announced == (job.id,)
        assert hung[0]["hung"] == 1
        assert cut[0]["hung"] == 1
        assert cut[0]["totals"] == finish.totals

    @pytest.mark.parametrize("cancelled", [False, True])
    async def test_the_stream_ends_only_once_a_sync_batch_call_of_a_job_returns(
        self, pools, clock, *, cancelled: bool
    ) -> None:
        started = threading.Event()
        release = threading.Event()
        calls: list[list[object]] = []

        def fetch(keys: Sequence[int]) -> dict[int, int]:
            calls.append(list(keys))
            started.set()
            clock.advance(RUNNING_TIMEOUT)
            release.wait(WAIT)
            return {key: key for key in keys}

        loader = Loader(fetch, window=3600)

        async def load() -> int:
            return await loader.load(1)

        def body() -> Rendered:
            return Rendered(str(drive(load)), "")

        coordinator = coordinator_over(pools())
        scope = RequestScope()
        session = new_session(facts=ASGI)
        session.scope = scope
        assert session.snapshot is not None
        session.snapshot.context.run(batch_scope.set, scope)
        queue_job(session, body, timeout=RUNNING_TIMEOUT)
        stream = coordinator.arun(session)
        try:
            settled = await anext(stream)
            closing = asyncio.ensure_future(stream.aclose())
            assert await asyncio.to_thread(started.wait, WAIT)
            await loop_turns()
            held = not closing.done()
            if cancelled:
                closing.cancel()
                await loop_turns()
            release.set()
            if cancelled:
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(closing, WAIT)
            else:
                await asyncio.wait_for(closing, WAIT)
        finally:
            release.set()
            await scope.close()
        (item,) = settled.items
        assert item.kind is ErrorKind.TIMEOUT
        assert held
        assert calls == [[1]]

    async def test_request_lane_jobs_queued_behind_a_parked_one_leave_its_batch(
        self, pools
    ) -> None:
        log: list[object] = []
        loader = Loader(recorded_fetch(log), window=3600)
        coordinator = coordinator_over(pools())
        scope = RequestScope()
        session = new_session(facts=ATOMIC_ASGI)
        session.scope = scope
        assert session.snapshot is not None
        session.snapshot.context.run(batch_scope.set, scope)
        queue_job(session, loading_body(loader, 1))
        queue_job(session, loading_body(loader, 2))
        try:
            async with ThreadSensitiveContext():
                batches = [batch async for batch in coordinator.arun(session)]
        finally:
            await scope.close()
        items = items_of(batches)
        assert sorted(html_of(item) for item in items.values()) == ["10", "20"]
        assert {item.timing.lane for item in items.values()} == {Lane.REQUEST}
        assert log == [[1], [2]]

    async def test_a_full_queue_runs_units_on_the_view_thread_under_a_permit(
        self,
    ) -> None:
        executor = FullPool()
        coordinator = coordinator_over(executor)
        batches, view = await consume_stream(coordinator, ASGI, ident_body, ident_body)
        assert {html_of(item) for item in items_of(batches).values()} == {str(view)}
        assert executor.refused == 2

    async def test_a_unit_neither_the_queue_nor_a_permit_takes_is_shed_once(
        self,
    ) -> None:
        permits = RequestPermits(1)
        assert permits.take()
        executor = FullPool()
        coordinator = coordinator_over(executor, permits=permits)
        batches, _ = await consume_stream(coordinator, ASGI, ident_body, ident_body)
        kinds = [item.kind for item in items_of(batches).values()]
        assert kinds == [ErrorKind.OVERLOADED, ErrorKind.OVERLOADED]
        assert executor.refused == 4
        assert coordinator.totals is not None
        assert coordinator.totals.shed == 2

    async def test_a_unit_queued_past_the_queue_timeout_runs_on_the_view_thread(
        self, clock
    ) -> None:
        executor = HeldPool()
        coordinator = coordinator_over(executor)
        with queue_timeout(1):
            consuming = asyncio.ensure_future(
                consume_stream(coordinator, ASGI, ident_body)
            )
            await until_loop(lambda: 1 in clock.armed)
            clock.advance(0.5)
            assert len(executor.queued) == 1
            clock.advance(0.5)
            batches, view = await consuming
        (item,) = items_of(batches).values()
        assert html_of(item) == str(view)
        assert item.timing.lane is Lane.REQUEST
        assert executor.queued == []

    async def test_a_unit_a_worker_runs_stays_with_it_as_a_queued_one_is_taken_over(
        self, clock
    ) -> None:
        taken = threading.Event()

        def queued() -> Rendered:
            taken.set()
            return ident_body()

        executor = StartedPool()
        coordinator = coordinator_over(executor)
        with queue_timeout(1):
            consuming = asyncio.ensure_future(
                consume_stream(coordinator, ASGI, waking_body(taken), queued)
            )
            await until_loop(lambda: 1 in clock.armed)
            clock.advance(1)
            batches, view = await consuming
        executor.join()
        lanes = {html_of(item): item.timing.lane for item in items_of(batches).values()}
        assert lanes == {"woken": Lane.POOL, str(view): Lane.REQUEST}

    async def test_a_queued_unit_waits_for_a_permit_to_be_taken_over(
        self, clock
    ) -> None:
        permits = RefusingPermits(1)
        assert permits.take()
        executor = HeldPool()
        coordinator = coordinator_over(executor, permits=permits)
        with queue_timeout(1):
            async with ThreadSensitiveContext():
                session, view = await sync_to_async(
                    view_session, thread_sensitive=True
                )(ASGI, ident_body)
                stream = coordinator.arun(session)
                first = asyncio.ensure_future(anext(stream))
                await until_loop(lambda: 1 in clock.armed)
                clock.advance(1)
                await until_loop(lambda: 2 in clock.armed)
                assert permits.refused > 0
                assert len(executor.queued) == 1
                assert not first.done()
                permits.release()
                clock.advance(1)
                batches = [await first]
                batches.extend([batch async for batch in stream])
        (item,) = items_of(batches).values()
        assert html_of(item) == str(view)

    async def test_aclose_drops_queued_units(self) -> None:
        executor = HeldPool()
        coordinator = coordinator_over(executor)
        async with ThreadSensitiveContext():
            session, _ = await sync_to_async(view_session, thread_sensitive=True)(ASGI)
            queue_job(session, ready_body("first"), parallel=False)
            queue_job(session, ready_body("queued"))
            stream = coordinator.arun(session)
            await anext(stream)
            await stream.aclose()
        assert await left_tasks() == []
        assert executor.queued == []
        assert coordinator.finish is not None
        assert coordinator.finish.totals.abandoned == 1

    async def test_a_capacity_reading_sheds_queued_units(self, clock) -> None:
        executor = HeldPool(stealable=False)
        coordinator = coordinator_over(
            executor, admission=ScriptedAdmission(Admit.POOL, Admit.SHED)
        )
        session = new_session(facts=ASGI, deadline=0.2, grace=3600.0, per_request=1)
        queue_job(session, ready_body("held"))
        queue_job(session, ready_body("shed"))
        consuming = asyncio.ensure_future(batches_of(coordinator.arun(session)))
        await until_loop(lambda: bool(clock.armed))
        clock.advance(0.2)
        batches = await consuming
        kinds = [item.kind for batch in batches for item in batch.items]
        assert kinds == [ErrorKind.OVERLOADED, ErrorKind.TIMEOUT]
        assert len(executor.cancelled) == 1
        assert executor.asked == []

    async def test_an_empty_session_finishes_at_once(self, pools) -> None:
        coordinator = coordinator_over(pools())
        session = new_session(facts=None)
        assert [batch async for batch in coordinator.arun(session)] == []
        assert coordinator.finish is not None
        assert not coordinator.finish.aborted
        assert coordinator.failed is False

    async def test_the_process_permits_serve_a_coordinator_without_them(
        self, pools
    ) -> None:
        install(pools(), ScriptedAdmission())
        coordinator: Coordinator = Coordinator()
        batches, view = await consume_stream(coordinator, ATOMIC_ASGI, ident_body)
        assert html_of(batches[0].items[0]) == str(view)

    async def test_a_machinery_failure_ends_the_async_stream(
        self, pools, caplog: pytest.LogCaptureFixture
    ) -> None:
        coordinator = coordinator_over(pools(), admission=FailingAdmission())
        session = new_session(facts=ASGI)
        queue_job(session, ready_body("a"))
        queue_job(session, ready_body("b"))
        with caplog.at_level(logging.ERROR, logger="next.defer"):
            assert [batch async for batch in coordinator.arun(session)] == []
        assert messages(caplog, "next.defer") == [base.FAILED]
        assert coordinator.finish is not None
        assert coordinator.finish.aborted
        assert coordinator.failed is True

    async def test_an_error_the_consumer_throws_propagates(self) -> None:
        coordinator = coordinator_over(HeldPool(stealable=False))
        session = new_session(facts=ASGI)
        queue_job(session, ready_body("first"), parallel=False)
        queue_job(session, ready_body("held"))
        stream = coordinator.arun(session)
        await anext(stream)
        with pytest.raises(ValueError, match="consumer broke"):
            await stream.athrow(ValueError("consumer broke"))
        assert coordinator.finish is not None
        assert coordinator.finish.aborted


@pytest.mark.parametrize(
    "signal",
    [
        pytest.param(boundary_jobs_cut, id="cut"),
        pytest.param(boundary_jobs_hung, id="hung"),
    ],
)
async def test_an_announce_runs_its_receivers_on_the_shared_pool(
    signal: Signal,
) -> None:
    threads: list[str] = []

    def receiver(sender: object, **kwargs: object) -> None:
        threads.append(threading.current_thread().name)

    # A recorder only records, and this receiver reads the thread it runs on.
    signal.connect(receiver, sender=Machine)
    try:
        await loop._announce(signal, {})
    finally:
        signal.disconnect(receiver, sender=Machine)
    [name] = threads
    assert name.startswith("next-shared-")
