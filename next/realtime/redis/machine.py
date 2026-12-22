"""The rules of a Redis subscription, told events and instants and never reading either.

A confirmed subscription is pinged once it stays idle, and one that may have missed
messages is lost for good, as its streams have to resync.
"""

import enum
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from next.realtime.messages import Message

from .codec import decode_message


CONFIRM_TIMEOUT: Final = 5.0
"""The seconds Redis has to acknowledge every channel of one subscribe."""

_UNCONFIRMED: Final = "Redis did not confirm the subscription in time."
_RECONNECTED: Final = (
    "Redis reconnected a subscription, so messages may have been lost."
)
_SILENT: Final = "Redis stopped answering on a subscription connection."

type Event = Mapping[str, Any]


@dataclass(eq=False, slots=True)
class Ask:
    """One subscribe, the channels it still waits for and the instant they are due."""

    waiting: set[str]
    due: float | None = None


@dataclass(frozen=True, slots=True)
class Deliver:
    """Hand a message to the stream."""

    message: Message


@dataclass(frozen=True, slots=True)
class Confirmed:
    """Tell whoever sent a subscribe that Redis acknowledged all its channels."""

    ask: Ask


@dataclass(frozen=True, slots=True)
class Lose:
    """End the subscription, which stays lost whatever Redis sends next."""

    reason: str


class Cue(enum.Enum):
    """The actions that carry nothing."""

    READ = "read"
    PROBE = "probe"


type Action = Deliver | Confirmed | Lose | Cue


class Subscription:
    """Decide what one Pub/Sub connection does next, for a thread and a loop alike."""

    def __init__(self, probe: float) -> None:
        """Ping after `probe` idle seconds, counted from the first confirmation."""
        self._probe = probe
        self._due: float | None = None
        self._probing = False
        self._lost: Lose | None = None
        self._asks: list[Ask] = []
        self._expected: dict[str, deque[Ask]] = {}

    def expect(self, channels: Iterable[str]) -> Ask:
        """Await the acknowledgements of a subscribe about to go out."""
        ask = Ask(set(channels))
        self._asks.append(ask)
        for channel in ask.waiting:
            self._expected.setdefault(channel, deque()).append(ask)
        return ask

    def sent(self, ask: Ask, now: float) -> float:
        """Return the instant the acknowledgements of a sent subscribe are due."""
        ask.due = now + CONFIRM_TIMEOUT
        return ask.due

    def wait(self, now: float) -> float:
        """Return how many seconds a read may last before a deadline comes."""
        owed = [ask.due for ask in self._asks if ask.due is not None]
        if self._due is not None:
            owed.append(self._due)
        return max(0.0, min(owed, default=now + self._probe) - now)

    def feed(self, event: Event | None, now: float) -> Action:
        """Take what a read returned, None for silence, and return what to do next.

        The event counts before the deadlines, so an answer at the last instant holds.
        """
        if self._lost is not None:
            return self._lost
        action = Cue.READ if event is None else self._take(event, now)
        return self.check(now) or self._idle(action, now)

    def check(self, now: float) -> Lose | None:
        """Lose the subscription once an acknowledgement is overdue."""
        overdue = any(ask.due is not None and ask.due <= now for ask in self._asks)
        return self._lose(_UNCONFIRMED) if overdue else self._lost

    def _take(self, event: Event, now: float) -> Action:
        """Return what one event calls for, any of them answering a ping."""
        self._probing = False
        kind = event.get("type")
        if kind == "subscribe":
            return self._acknowledge(event.get("channel", ""), now)
        message = decode_message(event.get("data")) if kind == "message" else None
        if message is None:
            return Cue.READ
        if self._due is not None:
            self._due = now + self._probe
        return Deliver(message)

    def _acknowledge(self, channel: str, now: float) -> Action:
        """Tick a channel off its oldest subscribe, one nobody sent being a reconnect.

        A client that reconnects subscribes again by itself and tells only through this.
        """
        asks = self._expected.get(channel)
        if asks is None:
            return self._lose(_RECONNECTED)
        ask = asks.popleft()
        if not asks:
            del self._expected[channel]
        ask.waiting.discard(channel)
        if ask.waiting:
            return Cue.READ
        self._asks.remove(ask)
        if self._due is None:
            self._due = now + self._probe
        return Confirmed(ask)

    def _idle(self, action: Action, now: float) -> Action:
        """Ping once the idle time passed, losing a connection that ignored the last."""
        if action is not Cue.READ or self._due is None or now < self._due:
            return action
        if self._probing:
            return self._lose(_SILENT)
        self._probing = True
        self._due = now + self._probe
        return Cue.PROBE

    def _lose(self, reason: str) -> Lose:
        """Keep the first reason a subscription was lost for."""
        if self._lost is None:
            self._lost = Lose(reason)
        return self._lost


__all__ = [
    "CONFIRM_TIMEOUT",
    "Action",
    "Ask",
    "Confirmed",
    "Cue",
    "Deliver",
    "Event",
    "Lose",
    "Subscription",
]
