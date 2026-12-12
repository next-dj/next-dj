import asyncio
import contextlib
import contextvars
import logging
import threading
from collections.abc import Callable, Coroutine, Iterator, Sequence
from typing import Any

import pytest
from asgiref.local import Local
from asgiref.sync import ThreadSensitiveContext, sync_to_async
from django.dispatch import Signal

from next.boundaries.failures import ErrorKind
from next.bridge import context, drive
from next.defer import Admit
from next.defer.coordinator import Coordinator, Emit, RequestPermits
from next.defer.coordinator.drivers import base, loop
from next.defer.coordinator.machine import Machine
from next.defer.coordinator.orphans import orphans
from next.defer.ledger import ResponseJobs
from next.defer.markers import Lane, LaneChoice, LaneFacts, PoolVerdict, Rendered
from next.defer.signals import boundary_jobs_cut, boundary_jobs_hung
from next.deps import Loader
from next.deps.runner import batch_scope
from next.deps.scope import RequestScope
from next.ports import Timer
from next.testing import ManualClock
from next.transactions import connections as thread_connections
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
from tests.defer.executors.shared import Connection, Connections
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

    @pytest.fixture(autouse=True)
    def _queued_units_stay_queued(self) -> Iterator[None]:
        """Keep the view thread from taking over pool units unless a test asks."""
        with queue_timeout(3600):
            yield

    def test_request_lane_jobs_land_on_the_view_thread_in_one_hop(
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
        batches, view = asyncio.run(
            consume_stream(coordinator, ATOMIC_ASGI, ident_body, ident_body, ident_body)
        )
        items = items_of(batches)
        assert {html_of(item) for item in items.values()} == {str(view)}
        assert len(hops) == 1
        assert executor.submitted == 0

    @pytest.mark.parametrize(
        "facts",
        [pytest.param(ATOMIC_ASGI, id="request"), pytest.param(ASGI, id="pool")],
    )
    def test_jobs_read_a_local_of_the_view(self, pools, facts: LaneFacts) -> None:
        async def server() -> list[str]:
            async with ThreadSensitiveContext():
                view_local.value = "set"
                session = new_session(facts=facts)
                queue_job(session, local_body)
                queue_job(session, local_body)
                coordinator = coordinator_over(pools())
                batches = [batch async for batch in coordinator.arun(session)]
            return [html_of(item) for item in items_of(batches).values()]

        assert asyncio.run(server()) == ["set", "set"]

    def test_a_request_lane_job_is_carried_by_the_hop_that_runs_it(
        self, pools, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        carries: list[object] = []

        def refuse(*args: object) -> None:
            carries.append(args)
            msg = "carried by a hop of its own"
            raise AssertionError(msg)

        monkeypatch.setattr(context, "_begin", refuse)

        async def server() -> list[str]:
            async with ThreadSensitiveContext():
                view_local.value = "set"
                session = new_session(facts=ATOMIC_ASGI)
                queue_job(session, local_body)
                coordinator = coordinator_over(pools())
                batches = [batch async for batch in coordinator.arun(session)]
            return [html_of(item) for item in items_of(batches).values()]

        assert asyncio.run(server()) == ["set"]
        assert carries == []

    def test_a_pool_job_is_carried_by_the_dispatch_that_queues_it(
        self, pools, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        carries: list[object] = []

        def refuse(*args: object) -> None:
            carries.append(args)
            msg = "carried by a hop of its own"
            raise AssertionError(msg)

        monkeypatch.setattr(context, "_begin", refuse)
        executor = pools()

        async def server() -> list[str]:
            async with ThreadSensitiveContext():
                view_local.value = "set"
                session, _ = await sync_to_async(view_session, thread_sensitive=True)(
                    ASGI, local_body, local_body
                )
                coordinator = coordinator_over(executor)
                batches = [batch async for batch in coordinator.arun(session)]
            return [html_of(item) for item in items_of(batches).values()]

        assert asyncio.run(server()) == ["set", "set"]
        assert executor.submitted == 2
        assert carries == []

    def test_pool_units_run_in_parallel_off_the_loop(self, pools) -> None:
        executor = pools()
        coordinator = coordinator_over(executor)
        barrier = threading.Barrier(3, timeout=WAIT)
        bodies = [meeting_body(barrier) for _ in range(3)]
        batches, view = asyncio.run(consume_stream(coordinator, ASGI, *bodies))
        assert executor.submitted == 3
        threads = {html_of(item) for item in items_of(batches).values()}
        assert len(threads) == 3
        assert str(view) not in threads

    def test_an_admitted_request_unit_without_a_permit_goes_to_the_pool(
        self, pools
    ) -> None:
        permits = RequestPermits(1)
        assert permits.take()
        coordinator = coordinator_over(
            pools(), admission=ScriptedAdmission(Admit.REQUEST), permits=permits
        )
        batches, _ = asyncio.run(consume_stream(coordinator, ASGI, ident_body))
        (item,) = items_of(batches).values()
        assert item.timing.lane is Lane.POOL
        assert item.timing.placement == LaneChoice(PoolVerdict.REQUEST_FULL)

    @pytest.mark.parametrize("permits_class", [LingeringPermits, ExpiringPermits])
    def test_a_forced_unit_waits_for_a_permit_until_its_deadline(
        self, pools, clock, permits_class: type[AwaitedPermits]
    ) -> None:
        permits = permits_class(1)
        assert permits.take()
        coordinator = coordinator_over(pools(), permits=permits)

        async def server() -> list[Emit]:
            async with ThreadSensitiveContext():
                session, _ = await sync_to_async(view_session, thread_sensitive=True)(
                    ATOMIC_ASGI, ident_body, deadline=0.2, grace=3600.0
                )
                consuming = asyncio.ensure_future(batches_of(coordinator.arun(session)))
                assert await asyncio.to_thread(permits.waiting.wait, WAIT)
                clock.advance(0.2)
                batches = await consuming
            assert await left_tasks() == []
            return batches

        (item,) = items_of(asyncio.run(server())).values()
        assert item.kind is ErrorKind.TIMEOUT
        permits.release()
        assert permits.take()

    def test_a_forced_unit_runs_once_a_permit_frees(self, pools) -> None:
        permits = AwaitedPermits(1)
        assert permits.take()
        coordinator = coordinator_over(pools(), permits=permits)

        async def server() -> tuple[list[Emit], int]:
            consuming = asyncio.ensure_future(
                consume_stream(coordinator, ATOMIC_ASGI, ident_body)
            )
            await asyncio.to_thread(permits.waiting.wait, WAIT)
            permits.release()
            return await consuming

        batches, view = asyncio.run(server())
        (item,) = items_of(batches).values()
        assert html_of(item) == str(view)
        assert permits.take()

    def test_a_batch_without_a_permit_sends_admitted_units_to_the_pool(
        self, pools
    ) -> None:
        permits = AwaitedPermits(1)
        assert permits.take()
        coordinator = coordinator_over(
            pools(), admission=ScriptedAdmission(Admit.REQUEST), permits=permits
        )

        async def server() -> tuple[ResponseJobs, int, list[Emit]]:
            async with ThreadSensitiveContext():
                session, view = await sync_to_async(
                    view_session, thread_sensitive=True
                )(ASGI)
                queue_job(session, ident_body)
                queue_job(session, ident_body, parallel=False)
                stream = coordinator.arun(session)
                first = asyncio.ensure_future(anext(stream))
                await asyncio.to_thread(permits.waiting.wait, WAIT)
                permits.release()
                batches = [await first]
                batches.extend([batch async for batch in stream])
            return session, view, batches

        session, view, batches = asyncio.run(server())
        chosen, forced = session.jobs
        items = items_of(batches)
        assert items[chosen.id].timing.placement == LaneChoice(PoolVerdict.REQUEST_FULL)
        assert items[chosen.id].timing.lane is Lane.POOL
        assert html_of(items[forced.id]) == str(view)

    def test_closing_mid_hop_skips_the_rest_of_the_batch(self, pools) -> None:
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

        async def server() -> list[asyncio.Task[Any]]:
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
            return [task for task in asyncio.all_tasks() if task is not current]

        assert asyncio.run(server()) == []
        assert ran == []
        assert coordinator.finish is not None
        assert coordinator.finish.aborted

    def test_a_wake_the_loop_fires_early_is_armed_again(self, pools) -> None:
        started, release, done = threading.Event(), threading.Event(), threading.Event()
        gated = gated_body(started, release)

        def body() -> Rendered:
            rendered = gated()
            done.set()
            return rendered

        coordinator = coordinator_over(pools())

        async def server() -> tuple[Emit, bool]:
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
                    return settled, done.is_set()
                finally:
                    release.set()
                    await stream.aclose()

        with EarlyClock() as clock:
            settled, returned = asyncio.run(server())
        (item,) = settled.items
        assert item.kind is ErrorKind.TIMEOUT
        assert not returned

    def test_a_cut_hands_a_hung_request_job_to_the_orphans_and_ends(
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

        async def server() -> tuple[list[Emit], str, bool, int]:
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
            return batches, job.id, ended_while_hung, held

        with listening(boundary_jobs_cut, cut), listening(boundary_jobs_hung, hung):
            batches, job_id, ended_while_hung, held = asyncio.run(server())
        assert ended_while_hung
        assert held == 1
        assert items_of(batches)[job_id].kind is ErrorKind.TIMEOUT
        finish = coordinator.finish
        assert finish is not None
        assert finish.cut
        ((announced,),) = [[entry["jobs"]] for entry in hung]
        assert announced == (job_id,)
        assert hung[0]["hung"] == 1
        assert cut[0]["hung"] == 1
        assert cut[0]["totals"] == finish.totals

    @pytest.mark.parametrize("cancelled", [False, True])
    def test_the_stream_ends_only_once_a_sync_batch_call_of_a_job_returns(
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

        async def server() -> tuple[Emit, bool]:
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
            return settled, held

        settled, held = asyncio.run(server())
        (item,) = settled.items
        assert item.kind is ErrorKind.TIMEOUT
        assert held
        assert calls == [[1]]

    def test_request_lane_jobs_queued_behind_a_parked_one_leave_its_batch(
        self, pools
    ) -> None:
        log: list[object] = []
        loader = Loader(recorded_fetch(log), window=3600)
        coordinator = coordinator_over(pools())

        async def server() -> list[Emit]:
            scope = RequestScope()
            session = new_session(facts=ATOMIC_ASGI)
            session.scope = scope
            assert session.snapshot is not None
            session.snapshot.context.run(batch_scope.set, scope)
            queue_job(session, loading_body(loader, 1))
            queue_job(session, loading_body(loader, 2))
            try:
                async with ThreadSensitiveContext():
                    return [batch async for batch in coordinator.arun(session)]
            finally:
                await scope.close()

        items = items_of(asyncio.run(server()))
        assert sorted(html_of(item) for item in items.values()) == ["10", "20"]
        assert {item.timing.lane for item in items.values()} == {Lane.REQUEST}
        assert log == [[1], [2]]

    def test_a_full_queue_runs_units_on_the_view_thread_under_a_permit(self) -> None:
        executor = FullPool()
        coordinator = coordinator_over(executor)
        batches, view = asyncio.run(
            consume_stream(coordinator, ASGI, ident_body, ident_body)
        )
        assert {html_of(item) for item in items_of(batches).values()} == {str(view)}
        assert executor.refused == 2

    def test_a_unit_neither_the_queue_nor_a_permit_takes_is_shed_once(self) -> None:
        permits = RequestPermits(1)
        assert permits.take()
        executor = FullPool()
        coordinator = coordinator_over(executor, permits=permits)
        batches, _ = asyncio.run(
            consume_stream(coordinator, ASGI, ident_body, ident_body)
        )
        kinds = [item.kind for item in items_of(batches).values()]
        assert kinds == [ErrorKind.OVERLOADED, ErrorKind.OVERLOADED]
        assert executor.refused == 4
        assert coordinator.totals is not None
        assert coordinator.totals.shed == 2

    def test_a_unit_queued_past_the_queue_timeout_runs_on_the_view_thread(self) -> None:
        executor = HeldPool()
        coordinator = coordinator_over(executor)
        with queue_timeout(0.01):
            batches, view = asyncio.run(consume_stream(coordinator, ASGI, ident_body))
        (item,) = items_of(batches).values()
        assert html_of(item) == str(view)
        assert item.timing.lane is Lane.REQUEST
        assert executor.queued == []

    def test_a_queued_unit_waits_for_a_permit_to_be_taken_over(self) -> None:
        permits = RefusingPermits(1)
        assert permits.take()
        executor = HeldPool()
        coordinator = coordinator_over(executor, permits=permits)

        async def server() -> tuple[list[Emit], int]:
            async with ThreadSensitiveContext():
                session, view = await sync_to_async(
                    view_session, thread_sensitive=True
                )(ASGI, ident_body)
                stream = coordinator.arun(session)
                first = asyncio.ensure_future(anext(stream))
                await until_loop(lambda: permits.refused > 0)
                assert len(executor.queued) == 1
                assert not first.done()
                permits.release()
                batches = [await first]
                batches.extend([batch async for batch in stream])
            return batches, view

        with queue_timeout(0.01):
            batches, view = asyncio.run(server())
        (item,) = items_of(batches).values()
        assert html_of(item) == str(view)

    def test_aclose_drops_queued_units(self) -> None:
        executor = HeldPool()
        coordinator = coordinator_over(executor)

        async def server() -> list[asyncio.Task[Any]]:
            async with ThreadSensitiveContext():
                session, _ = await sync_to_async(view_session, thread_sensitive=True)(
                    ASGI
                )
                queue_job(session, ready_body("first"), parallel=False)
                queue_job(session, ready_body("queued"))
                stream = coordinator.arun(session)
                await anext(stream)
                await stream.aclose()
            return await left_tasks()

        assert asyncio.run(server()) == []
        assert executor.queued == []
        assert coordinator.finish is not None
        assert coordinator.finish.totals.abandoned == 1

    def test_a_capacity_reading_sheds_queued_units(self, clock) -> None:
        executor = HeldPool(stealable=False)
        coordinator = coordinator_over(
            executor, admission=ScriptedAdmission(Admit.POOL, Admit.SHED)
        )

        async def server() -> list[Emit]:
            session = new_session(facts=ASGI, deadline=0.2, grace=3600.0, per_request=1)
            queue_job(session, ready_body("held"))
            queue_job(session, ready_body("shed"))
            consuming = asyncio.ensure_future(batches_of(coordinator.arun(session)))
            await until_loop(lambda: bool(clock.armed))
            clock.advance(0.2)
            return await consuming

        batches = asyncio.run(server())
        kinds = [item.kind for batch in batches for item in batch.items]
        assert kinds == [ErrorKind.OVERLOADED, ErrorKind.TIMEOUT]
        assert len(executor.cancelled) == 1
        assert executor.asked == []

    def test_an_empty_session_finishes_at_once(self, pools) -> None:
        coordinator = coordinator_over(pools())

        async def server() -> list[Emit]:
            return [batch async for batch in coordinator.arun(new_session(facts=None))]

        assert asyncio.run(server()) == []
        assert coordinator.finish is not None
        assert not coordinator.finish.aborted
        assert coordinator.failed is False

    def test_the_process_permits_serve_a_coordinator_without_them(self, pools) -> None:
        install(pools(), ScriptedAdmission())
        coordinator: Coordinator = Coordinator()
        batches, view = asyncio.run(
            consume_stream(coordinator, ATOMIC_ASGI, ident_body)
        )
        assert html_of(batches[0].items[0]) == str(view)

    def test_a_machinery_failure_ends_the_async_stream(
        self, pools, caplog: pytest.LogCaptureFixture
    ) -> None:
        coordinator = coordinator_over(pools(), admission=FailingAdmission())

        async def server() -> list[Emit]:
            session = new_session(facts=ASGI)
            queue_job(session, ready_body("a"))
            queue_job(session, ready_body("b"))
            return [batch async for batch in coordinator.arun(session)]

        with caplog.at_level(logging.ERROR, logger="next.defer"):
            assert asyncio.run(server()) == []
        assert messages(caplog, "next.defer") == [base.FAILED]
        assert coordinator.finish is not None
        assert coordinator.finish.aborted
        assert coordinator.failed is True

    def test_an_error_the_consumer_throws_propagates(self) -> None:
        coordinator = coordinator_over(HeldPool(stealable=False))

        async def server() -> None:
            session = new_session(facts=ASGI)
            queue_job(session, ready_body("first"), parallel=False)
            queue_job(session, ready_body("held"))
            stream = coordinator.arun(session)
            await anext(stream)
            await stream.athrow(ValueError("consumer broke"))

        with pytest.raises(ValueError, match="consumer broke"):
            asyncio.run(server())
        assert coordinator.finish is not None
        assert coordinator.finish.aborted


@pytest.mark.parametrize(
    "signal",
    [
        pytest.param(boundary_jobs_cut, id="cut"),
        pytest.param(boundary_jobs_hung, id="hung"),
    ],
)
def test_an_announce_closes_the_connections_its_receivers_opened(
    signal: Signal, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Connections()
    monkeypatch.setattr(thread_connections, "connections", held)
    opened: list[Connection] = []

    def receiver(sender: object, **kwargs: object) -> None:
        conn = Connection()
        held.hold(conn)
        opened.append(conn)

    # A recorder only records, and this receiver opens a connection on its own thread.
    signal.connect(receiver, sender=Machine)
    try:
        asyncio.run(loop._announce(signal, {}))
    finally:
        signal.disconnect(receiver, sender=Machine)
    [conn] = opened
    assert conn.closed.is_set()
