"""A clock a test moves by hand, so no deadline of the framework races real time."""

from __future__ import annotations

import threading
from concurrent import futures
from contextlib import suppress
from typing import TYPE_CHECKING, Any, Self, override

from next.caches import lock
from next.ports import Clock, clock_slot, current_clock


if TYPE_CHECKING:
    from asyncio import AbstractEventLoop
    from collections.abc import Callable
    from concurrent.futures import Future
    from queue import SimpleQueue
    from types import TracebackType

    from next.ports import Timer


class _Alarm:
    """One call the clock owes at an instant, until it fires or is cancelled."""

    __slots__ = ("at", "call", "cancelled")

    def __init__(self, at: float, call: Callable[[], object]) -> None:
        """Owe `call` at the instant `at`."""
        self.at = at
        self.call = call
        self.cancelled = False

    def cancel(self) -> None:
        """Drop the call unless it already fired."""
        self.cancelled = True


class _LoopCall:
    """A callback a manual clock hands to its loop once its instant comes."""

    __slots__ = ("alarm", "args", "callback", "cancelled", "loop")

    alarm: _Alarm

    def __init__(
        self,
        loop: AbstractEventLoop,
        callback: Callable[..., object],
        args: tuple[object, ...],
    ) -> None:
        """Hold the call for `loop`, armed by the clock right after."""
        self.loop = loop
        self.callback = callback
        self.args = args
        self.cancelled = False

    def fire(self) -> None:
        """Hand the call to the loop, which a closed loop never runs."""
        with suppress(RuntimeError):
            self.loop.call_soon_threadsafe(self.run)

    def run(self) -> None:
        """Run the callback on the loop unless it was cancelled meanwhile."""
        if not self.cancelled:
            self.callback(*self.args)

    def cancel(self) -> None:
        """Drop the call, also once handed to the loop but not yet run."""
        self.cancelled = True
        self.alarm.cancel()


class ManualClock(Clock):
    """A clock that stands still until `advance` moves it, firing what fell due.

    Entering it binds it to `clock_slot`, and leaving binds the clock it replaced.
    """

    def __init__(self, start: float = 0.0) -> None:
        """Stand at the instant `start`."""
        self._now = start
        self._lock = lock()
        self._alarms: list[_Alarm] = []
        self._replaced: list[Clock] = []

    @override
    def now(self) -> float:
        """Return the instant the clock stands at."""
        return self._now

    @property
    def armed(self) -> tuple[float, ...]:
        """Return the instants of the waits and timers still owed, earliest first."""
        with self._lock:
            return tuple(sorted(alarm.at for alarm in self._live()))

    def advance(self, seconds: float) -> None:
        """Move the clock `seconds` ahead and fire, in instant order, what fell due."""
        if seconds < 0:
            msg = "A clock only moves forward."
            raise ValueError(msg)
        with self._lock:
            self._now = now = self._now + seconds
            live = self._live()
            due = sorted((alarm for alarm in live if alarm.at <= now), key=_instant)
            self._alarms = [alarm for alarm in live if alarm.at > now]
        for alarm in due:
            alarm.call()

    @override
    def wait(self, future: Future[Any], until: float | None) -> None:
        """Block until `future` is done or the clock reaches `until`, `None` never."""
        if until is None:
            futures.wait((future,))
            return
        woken = threading.Event()
        future.add_done_callback(lambda _: woken.set())
        alarm = self._arm(until, woken.set)
        try:
            woken.wait()
        finally:
            alarm.cancel()

    @override
    def take[T](
        self, queue: SimpleQueue[T], until: float | None, wake: Callable[[], object]
    ) -> T:
        """Return the next item of `queue`, raising `Empty` once `until` passed.

        The clock calls `wake` as it reaches `until`, which ends the blocking `get`.
        """
        if until is None:
            return queue.get()
        if until <= self._now:
            return queue.get_nowait()
        alarm = self._arm(until, wake)
        try:
            return queue.get()
        finally:
            alarm.cancel()

    @override
    def call_at[*Ts](
        self,
        loop: AbstractEventLoop,
        at: float,
        callback: Callable[[*Ts], object],
        *args: *Ts,
    ) -> Timer:
        """Run `callback(*args)` on `loop` once the clock reaches `at`."""
        call = _LoopCall(loop, callback, args)
        call.alarm = self._arm(at, call.fire)
        return call

    def _live(self) -> list[_Alarm]:
        """Return the alarms no one cancelled, which the lock guards."""
        return [alarm for alarm in self._alarms if not alarm.cancelled]

    def _arm(self, at: float, call: Callable[[], object]) -> _Alarm:
        """Owe `call` at the instant `at`, calling it at once when that has come."""
        alarm = _Alarm(at, call)
        with self._lock:
            if at > self._now:
                self._alarms = [*self._live(), alarm]
                return alarm
        call()
        return alarm

    def __enter__(self) -> Self:
        """Bind the clock to `clock_slot`, so every deadline reads it."""
        self._replaced.append(current_clock())
        clock_slot.set(self)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Bind the clock this one replaced."""
        clock_slot.set(self._replaced.pop())


def _instant(alarm: _Alarm) -> float:
    """Return the instant an alarm is owed at."""
    return alarm.at


__all__ = ["ManualClock"]
