"""Signal capture utility for tests.

`SignalRecorder` stores every emission of the given signals as a `SignalEvent`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Self

from django.dispatch import Signal

from next import signals as framework_signals


if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from types import TracebackType


@dataclass(frozen=True, slots=True)
class SignalEvent:
    """Single captured emission of a Django signal."""

    signal: Signal
    sender: Any
    kwargs: dict[str, Any]


class SignalRecorder:
    """Record every emission of the given signals until `stop` is called.

    A `where` filter keeps only the events a test owns, as a signal fires process-wide.
    """

    def __init__(
        self, *signals: Signal, where: Callable[[SignalEvent], bool] | None = None
    ) -> None:
        """Accept one or more Django signals to record and an optional event filter."""
        if not signals:
            msg = "SignalRecorder requires at least one signal"
            raise ValueError(msg)
        self.signals: tuple[Signal, ...] = signals
        self.where = where
        self.events: list[SignalEvent] = []
        self._started: bool = False

    def start(self) -> Self:
        """Connect receivers for every tracked signal and return self."""
        if self._started:
            return self
        for signal in self.signals:
            signal.connect(self._receiver, weak=False)
        self._started = True
        return self

    def stop(self) -> None:
        """Disconnect receivers for every tracked signal."""
        if not self._started:
            return
        for signal in self.signals:
            signal.disconnect(self._receiver)
        self._started = False

    def _receiver(self, sender: object, signal: Signal, **kwargs: object) -> None:
        event = SignalEvent(signal=signal, sender=sender, kwargs=dict(kwargs))
        if self.where is None or self.where(event):
            self.events.append(event)

    def __enter__(self) -> Self:
        """Start recording on context entry."""
        return self.start()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Stop recording on context exit."""
        self.stop()

    def __iter__(self) -> Iterator[SignalEvent]:
        """Iterate over captured events in emission order."""
        return iter(self.events)

    def __len__(self) -> int:
        """Return the number of captured events."""
        return len(self.events)

    def events_for(self, signal: Signal) -> list[SignalEvent]:
        """Return every captured event emitted by the given signal."""
        return [event for event in self.events if event.signal is signal]

    def first_for(self, signal: Signal) -> SignalEvent:
        """Return the first captured event for `signal` or raise `LookupError`."""
        for event in self.events:
            if event.signal is signal:
                return event
        msg = f"No captured events for signal {signal!r}"
        raise LookupError(msg)

    def last_for(self, signal: Signal) -> SignalEvent:
        """Return the last captured event for `signal` or raise `LookupError`."""
        for event in reversed(self.events):
            if event.signal is signal:
                return event
        msg = f"No captured events for signal {signal!r}"
        raise LookupError(msg)

    def clear(self) -> None:
        """Drop every captured event without disconnecting."""
        self.events.clear()


def capture_signals(
    *signals: Signal, where: Callable[[SignalEvent], bool] | None = None
) -> SignalRecorder:
    """Return a started `SignalRecorder` for use as a context manager.

    Equivalent to `SignalRecorder(*signals, where=where).start()`, spelled as a verb.
    """
    return SignalRecorder(*signals, where=where).start()


def of_request(request: object) -> Callable[[SignalEvent], bool]:
    """Return a `where` filter keeping the events sent for `request`."""
    return _carrying("request", request)


def of_connection(stream: object) -> Callable[[SignalEvent], bool]:
    """Return a `where` filter keeping the events a realtime `stream` announced."""
    return _carrying("connection", stream)


def _carrying(name: str, value: object) -> Callable[[SignalEvent], bool]:
    """Return a filter keeping the events whose `name` argument is `value` itself."""

    def where(event: SignalEvent) -> bool:
        return event.kwargs.get(name) is value

    return where


def capture_framework_signals() -> SignalRecorder:
    """Return a recorder connected to every signal in `next.signals.__all__`.

    Handy when a test verifies that nothing unexpected fires.
    """
    exported = (getattr(framework_signals, name) for name in framework_signals.__all__)
    tracked = tuple(value for value in exported if isinstance(value, Signal))
    return SignalRecorder(*tracked).start()


__all__ = [
    "SignalEvent",
    "SignalRecorder",
    "capture_framework_signals",
    "capture_signals",
    "of_connection",
    "of_request",
]
