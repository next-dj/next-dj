import asyncio
import threading
from concurrent.futures import Future
from queue import Empty, SimpleQueue
from unittest.mock import Mock

import pytest

from next.ports import current_clock
from next.testing import ManualClock
from tests.support.clocks import advancing
from tests.support.waits import WAIT, until_loop


class TestManualClock:
    """The clock stands still until a test moves it, which fires what fell due."""

    def test_it_stands_at_its_start_until_advanced(self) -> None:
        clock = ManualClock(5.0)
        assert clock.now() == 5.0
        clock.advance(2.5)
        assert clock.now() == 7.5

    def test_it_never_moves_back(self) -> None:
        with pytest.raises(ValueError, match="only moves forward"):
            ManualClock().advance(-1.0)

    def test_entering_binds_it_and_leaving_binds_the_clock_it_replaced(self) -> None:
        before = current_clock()
        with ManualClock() as outer:
            with ManualClock() as inner:
                assert current_clock() is inner
            assert current_clock() is outer
        assert current_clock() is before


class TestLoopTimers:
    """A loop timer runs on its loop once an advance reaches its instant."""

    def test_an_advance_runs_the_due_timers_in_instant_order(self) -> None:
        clock = ManualClock()
        fired: list[float] = []

        async def scenario() -> tuple[float, ...]:
            loop = asyncio.get_running_loop()
            for at in (3.0, 1.0, 2.0, 9.0):
                clock.call_at(loop, at, fired.append, at)
            clock.advance(5.0)
            await until_loop(lambda: len(fired) == 3)
            return clock.armed

        assert asyncio.run(scenario()) == (9.0,)
        assert fired == [1.0, 2.0, 3.0]

    def test_a_timer_already_due_runs_on_the_next_loop_turn(self) -> None:
        clock = ManualClock(1.0)
        fired: list[str] = []

        async def scenario() -> list[str]:
            clock.call_at(asyncio.get_running_loop(), 0.5, fired.append, "due")
            seen = list(fired)
            await until_loop(lambda: bool(fired))
            return seen

        assert asyncio.run(scenario()) == []
        assert fired == ["due"]

    @pytest.mark.parametrize(
        "advance",
        [pytest.param(0.0, id="before_its_instant"), pytest.param(1.0, id="once_due")],
    )
    def test_a_cancelled_timer_never_runs(self, advance: float) -> None:
        clock = ManualClock()
        fired: list[str] = []

        async def scenario() -> tuple[float, ...]:
            timer = clock.call_at(asyncio.get_running_loop(), 1.0, fired.append, "x")
            clock.advance(advance)
            timer.cancel()
            await asyncio.sleep(0)
            return clock.armed

        assert asyncio.run(scenario()) == ()
        assert fired == []

    def test_a_timer_of_a_closed_loop_is_dropped(self) -> None:
        clock = ManualClock()
        fired: list[str] = []
        loop = asyncio.new_event_loop()
        clock.call_at(loop, 1.0, fired.append, "x")
        loop.close()
        clock.advance(1.0)
        assert fired == []


class TestThreadWaits:
    """A blocking wait ends at its instant only once an advance reaches it."""

    def test_wait_without_an_instant_ends_with_its_future(self) -> None:
        future: Future[int] = Future()
        future.set_result(1)
        ManualClock().wait(future, None)
        assert future.done()

    def test_wait_past_its_instant_returns_at_once(self) -> None:
        clock = ManualClock(2.0)
        future: Future[int] = Future()
        clock.wait(future, 1.0)
        assert not future.done()

    def test_wait_ends_once_an_advance_reaches_its_instant(self) -> None:
        clock = ManualClock()
        future: Future[int] = Future()
        with advancing(clock, 1.0):
            clock.wait(future, 1.0)
        assert not future.done()
        assert clock.armed == ()

    def test_wait_ends_with_its_future_and_drops_its_instant(self) -> None:
        clock = ManualClock()
        future: Future[int] = Future()
        timer = threading.Timer(0.0, future.set_result, (1,))
        timer.start()
        clock.wait(future, 1.0)
        timer.join(WAIT)
        assert future.result(0) == 1
        assert clock.armed == ()

    @pytest.mark.parametrize(
        ("now", "until"),
        [
            pytest.param(0.0, None, id="without_an_instant"),
            pytest.param(2.0, 1.0, id="past_its_instant"),
            pytest.param(0.0, 1.0, id="before_its_instant"),
        ],
    )
    def test_take_returns_an_item_already_queued(
        self, now: float, until: float | None
    ) -> None:
        clock = ManualClock(now)
        queue: SimpleQueue[int] = SimpleQueue()
        queue.put(7)
        assert clock.take(queue, until, Mock()) == 7
        assert clock.armed == ()

    def test_take_past_its_instant_on_an_empty_queue_raises_empty(self) -> None:
        with pytest.raises(Empty):
            ManualClock(2.0).take(SimpleQueue(), 1.0, Mock())

    def test_take_calls_wake_once_an_advance_reaches_its_instant(self) -> None:
        clock = ManualClock()
        queue: SimpleQueue[int | None] = SimpleQueue()
        with advancing(clock, 1.0):
            taken = clock.take(queue, 1.0, lambda: queue.put(None))
        assert taken is None
        assert queue.empty()
