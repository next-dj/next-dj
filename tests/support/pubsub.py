import asyncio
from collections import deque
from collections.abc import Awaitable, Iterable, Mapping

import fakeredis
import fakeredis.aioredis

from next.realtime import RedisBroker
from next.testing import ManualClock
from tests.support.realtime import FakeServerBroker, refresh_envelope


type Event = Mapping[str, object]

SILENCE = object()
"""A read of a scripted connection that meets nothing until its timeout passed."""


def acknowledged(topic: str) -> Event:
    """Return the event Redis answers a subscribe to the channel of `topic` with."""
    return {"type": "subscribe", "channel": f"next:topic:{topic}"}


def delivered(payload: object, topic: str = "a") -> Event:
    """Return the event of one payload published on the channel of `topic`."""
    return {"type": "message", "channel": f"next:topic:{topic}", "data": payload}


class PubSubScript:
    """The commands one scripted Pub/Sub connection got and the events it still owes.

    A silent read moves the clock by its whole timeout, so no test waits for real time.
    """

    def __init__(
        self, clock: ManualClock, *events: object, acknowledges: bool = True
    ) -> None:
        """Owe `events`, acknowledging every subscribe itself unless told not to."""
        self.clock = clock
        self.events: deque[object] = deque(events)
        self.acknowledges = acknowledges
        self.calls: list[tuple[str, ...]] = []
        self.failures: dict[str, BaseException] = {}
        self.gates: dict[str, asyncio.Event] = {}
        self.pushed = asyncio.Event()

    def push(self, *events: object) -> None:
        """Owe `events` after the ones still unread."""
        self.events.extend(events)
        self.pushed.set()

    def record(self, name: str, arguments: Iterable[str] = ()) -> None:
        """Note one command, raising the failure the test planned for it."""
        self.calls.append((name, *arguments))
        if name in self.failures:
            raise self.failures[name]

    def named(self, name: str) -> list[tuple[str, ...]]:
        """Return the arguments of every call of one command."""
        return [arguments for called, *arguments in self.calls if called == name]

    def subscribed(self, channels: tuple[str, ...]) -> None:
        """Note a subscribe and owe its acknowledgements."""
        self.record("subscribe", channels)
        if self.acknowledges:
            self.push(*({"type": "subscribe", "channel": c} for c in channels))

    def read(self, timeout: float) -> object:
        """Return the next event, None after a silence that moved the clock."""
        event = self.events.popleft() if self.events else SILENCE
        if isinstance(event, BaseException):
            raise event
        if event is SILENCE:
            self.clock.advance(timeout)
            return None
        return event


class ScriptedPubSub:
    """The blocking connection of a script, silent once its events ran out."""

    def __init__(self, script: PubSubScript) -> None:
        """Read `script`."""
        self.script = script

    def subscribe(self, *channels: str) -> None:
        self.script.subscribed(channels)

    def get_message(self, *, timeout: float) -> object:
        return self.script.read(timeout)

    def ping(self, message: str) -> None:
        self.script.record("ping", (message,))

    def close(self) -> None:
        self.script.record("close")


class ScriptedAsyncPubSub:
    """The event loop connection of a script, waiting for a push without an event."""

    def __init__(self, script: PubSubScript) -> None:
        """Read `script`."""
        self.script = script

    async def _passed(self, name: str) -> None:
        gate = self.script.gates.get(name)
        if gate is not None:
            await gate.wait()

    async def subscribe(self, *channels: str) -> None:
        self.script.calls.append(("subscribing", *channels))
        await self._passed("subscribe")
        self.script.subscribed(channels)

    async def unsubscribe(self, *channels: str) -> None:
        self.script.record("unsubscribe", channels)

    def get_message(self, *, timeout: float) -> Awaitable[object]:
        return self._read(timeout)

    async def _read(self, seconds: float) -> object:
        while not self.script.events:
            self.script.pushed.clear()
            await self.script.pushed.wait()
        return self.script.read(seconds)

    async def ping(self, message: str) -> None:
        self.script.record("ping", (message,))

    async def aclose(self) -> None:
        self.script.record("close")


class ScriptedRedisBroker(FakeServerBroker):
    """A Redis broker whose subscriptions read a script, its commands a fake server."""

    def __init__(self, script: PubSubScript, **kwargs: object) -> None:
        """Hand every subscription of the broker the same `script`."""
        self.script = script
        super().__init__(fakeredis.FakeServer(), **kwargs)

    def create_client(self, url, options, *, asynchronous):
        client = super().create_client(url, options, asynchronous=asynchronous)
        kind = ScriptedAsyncPubSub if asynchronous else ScriptedPubSub
        client.pubsub = lambda: kind(self.script)
        return client


def published_frame(broker: RedisBroker, topic: str = "a") -> tuple[Event, object]:
    """Publish on a fake server and return the event it sent and the message."""
    client = fakeredis.FakeRedis(server=broker.server, decode_responses=True)
    with client.pubsub() as listener:
        listener.subscribe(f"next:topic:{topic}")
        listener.get_message(timeout=1)
        message = broker.publish(topic, refresh_envelope())
        return listener.get_message(timeout=1), message
