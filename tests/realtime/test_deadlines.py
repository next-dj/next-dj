import asyncio

import pytest

from next.realtime.deadlines import bounded, pause, unfinished, within
from tests.support.realtime import ServerClock
from tests.support.waits import WAIT, until_loop


async def _held(seconds: float) -> None:
    async with within(seconds):
        await asyncio.Event().wait()


class TestWithin:
    async def test_a_block_ends_once_its_seconds_passed(
        self, clock: ServerClock
    ) -> None:
        running = asyncio.ensure_future(_held(5))
        await until_loop(lambda: clock.armed == (5,))
        clock.advance(4.9)
        assert clock.armed == (5,)
        clock.advance(0.1)
        async with asyncio.timeout(WAIT):
            with pytest.raises(TimeoutError):
                await running

    async def test_no_seconds_end_the_block_at_its_first_wait(
        self, clock: ServerClock
    ) -> None:
        async with asyncio.timeout(WAIT):
            with pytest.raises(TimeoutError):
                await _held(0)
        assert clock.now() == 0

    async def test_a_block_that_ends_first_drops_its_deadline(
        self, clock: ServerClock
    ) -> None:
        async with within(5):
            assert clock.armed == (5,)
        assert clock.armed == ()

    async def test_a_timeout_the_block_raised_passes_unchanged(
        self, clock: ServerClock
    ) -> None:
        inner = TimeoutError("inner")
        with pytest.raises(TimeoutError) as caught:
            async with within(5):
                raise inner
        assert caught.value is inner
        assert clock.armed == ()

    async def test_an_outer_cancel_at_the_deadline_stays_a_cancel(
        self, clock: ServerClock
    ) -> None:
        running = asyncio.ensure_future(_held(5))
        await until_loop(lambda: clock.armed == (5,))
        clock.advance(5)
        running.cancel()
        await asyncio.wait((running,))
        assert running.cancelled()


class TestBounded:
    async def test_the_clock_resolves_a_waiter_nobody_woke(
        self, clock: ServerClock
    ) -> None:
        waiter = asyncio.get_running_loop().create_future()
        waiting = asyncio.ensure_future(bounded(waiter, 5))
        await until_loop(lambda: clock.armed == (5,))
        clock.advance(5)
        async with asyncio.timeout(WAIT):
            assert await waiting is None
        assert waiter.done()

    async def test_a_woken_waiter_drops_its_deadline(self, clock: ServerClock) -> None:
        waiter = asyncio.get_running_loop().create_future()
        waiter.set_result(None)
        await bounded(waiter, 5)
        assert clock.armed == ()

    async def test_a_pause_lasts_its_seconds(self, clock: ServerClock) -> None:
        pausing = asyncio.ensure_future(pause(5))
        await until_loop(lambda: clock.armed == (5,))
        assert not pausing.done()
        clock.advance(5)
        async with asyncio.timeout(WAIT):
            assert await pausing is None


class TestUnfinished:
    async def test_only_the_tasks_that_run_on_are_returned(
        self, clock: ServerClock
    ) -> None:
        quick = asyncio.ensure_future(asyncio.sleep(0))
        slow = asyncio.ensure_future(asyncio.Event().wait())
        waiting = asyncio.ensure_future(unfinished((quick, slow), 5))
        await until_loop(lambda: clock.armed == (5,) and quick.done())
        clock.advance(5)
        async with asyncio.timeout(WAIT):
            assert await waiting == {slow}
        slow.cancel()

    async def test_finished_tasks_and_no_tasks_wait_for_nothing(
        self, clock: ServerClock
    ) -> None:
        quick = asyncio.ensure_future(asyncio.sleep(0))
        async with asyncio.timeout(WAIT):
            assert await unfinished((quick,), 5) == set()
            assert await unfinished((), 5) == set()
        assert clock.now() == 0
