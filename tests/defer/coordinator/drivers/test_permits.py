import asyncio
import threading
from collections.abc import Callable

import pytest
from django.test import override_settings

from next.defer.coordinator import RequestPermits, request_permits
from next.ports import current_clock
from next.testing import ManualClock
from tests.defer.coordinator.drivers.doubles import WAIT
from tests.support.waits import until_loop


class _Interleaved:
    """A lock that runs `between` once, right after its next release."""

    between: Callable[[], object] | None

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.between = None

    def __enter__(self) -> bool:
        return self._lock.acquire()

    def __exit__(self, *exc: object) -> None:
        self._lock.release()
        between, self.between = self.between, None
        if between is not None:
            between()


class _Closing:
    """A loop that reads as running, closed by the time the hand-off reaches it."""

    def is_running(self) -> bool:
        return True

    def call_soon_threadsafe(self, *_args: object) -> None:
        msg = "Event loop is closed"
        raise RuntimeError(msg)


def _closed(loop: asyncio.AbstractEventLoop) -> asyncio.AbstractEventLoop:
    loop.close()
    return loop


class TestRequestPermits:
    """Tests for ``RequestPermits`` and the process permits."""

    def test_a_release_beside_a_queueing_waiter_reaches_it(self) -> None:
        permits = RequestPermits(1)
        assert permits.take()
        lock = _Interleaved()
        permits._lock = lock

        async def scenario() -> bool:
            lock.between = permits.release
            return await permits.wait(current_clock().now() + WAIT)

        assert asyncio.run(scenario())
        assert not permits.take()

    def test_take_spends_the_free_permits(self) -> None:
        permits = RequestPermits(1)
        assert permits.take()
        assert not permits.take()
        permits.release()
        assert permits.take()

    def test_wait_returns_at_once_with_a_free_permit(self) -> None:
        permits = RequestPermits(1)
        assert asyncio.run(permits.wait(current_clock().now()))

    def test_wait_gives_up_at_its_deadline(self) -> None:
        permits = RequestPermits(1)
        assert permits.take()

        async def scenario() -> bool:
            waiting = asyncio.ensure_future(permits.wait(1.0))
            await until_loop(lambda: clock.armed == (1.0,))
            clock.advance(1.0)
            return await waiting

        with ManualClock() as clock:
            assert not asyncio.run(scenario())
        permits.release()
        assert permits.take()

    def test_a_released_permit_reaches_the_oldest_waiter(self) -> None:
        permits = RequestPermits(1)
        assert permits.take()

        async def scenario() -> bool:
            waiting = asyncio.ensure_future(permits.wait(current_clock().now() + WAIT))
            await asyncio.sleep(0)
            permits.release()
            return await waiting

        assert asyncio.run(scenario())
        assert not permits.take()

    def test_a_cancelled_waiter_leaves_without_a_permit(self) -> None:
        permits = RequestPermits(1)
        assert permits.take()

        async def scenario() -> None:
            waiting = asyncio.ensure_future(permits.wait(current_clock().now() + WAIT))
            await asyncio.sleep(0)
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting

        asyncio.run(scenario())
        assert not permits.take()
        permits.release()
        assert permits.take()

    @pytest.mark.parametrize(
        "granted", [pytest.param(True, id="granted"), pytest.param(False, id="expired")]
    )
    def test_a_waiter_that_left_hands_back_only_a_permit_it_was_granted(
        self, *, granted: bool
    ) -> None:
        permits = RequestPermits(1)
        assert permits.take()
        loop = asyncio.new_event_loop()
        try:
            waiter: asyncio.Future[bool] = loop.create_future()
            waiter.set_result(granted)
            permits._leave((loop, waiter))
        finally:
            loop.close()
        assert permits.take() is granted

    @pytest.mark.parametrize(
        "unable",
        [
            pytest.param(_closed, id="closed"),
            pytest.param(lambda loop: loop, id="stopped"),
            pytest.param(lambda _loop: _Closing(), id="closing"),
        ],
    )
    def test_a_waiter_whose_loop_cannot_take_the_permit_is_skipped(
        self, unable: Callable[[asyncio.AbstractEventLoop], object]
    ) -> None:
        permits = RequestPermits(1)
        assert permits.take()
        loop = asyncio.new_event_loop()
        stale: asyncio.Future[bool] = loop.create_future()
        try:
            permits._waiters.append((unable(loop), stale))
            permits.release()
        finally:
            loop.close()
        assert not permits._waiters
        assert permits.take()

    def test_a_grant_to_a_waiter_that_left_frees_the_permit(self) -> None:
        permits = RequestPermits(1)
        assert permits.take()

        async def scenario() -> None:
            gone: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
            gone.cancel()
            permits._grant(gone)

        asyncio.run(scenario())
        assert permits.take()

    def test_the_process_permits_follow_max_request_jobs(self) -> None:
        options = {"EXECUTOR": {"MAX_REQUEST_JOBS": 3}}
        with override_settings(NEXT_FRAMEWORK={"DEFER": options}):
            held = request_permits()
            assert held.limit == 3
            assert request_permits() is held
