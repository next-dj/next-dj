"""The connections of a Redis subscription, read as its rules decide."""

import asyncio
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import AbstractContextManager
from typing import Final, Protocol, override

from next.ports import current_clock
from next.realtime.deadlines import retrieved, wake
from next.realtime.errors import BrokerConnectionError
from next.realtime.hub import BrokerFeed
from next.realtime.messages import Message

from .machine import Action, Ask, Confirmed, Cue, Deliver, Event, Lose, Subscription


_LEAST_READ: Final = 0.01
_LIVENESS: Final = "next-realtime-liveness"
_CLOSED: Final = "The Redis feed closed before Redis confirmed the subscription."


class PubSub(Protocol):
    """The sync Pub/Sub connection of one subscription."""

    def subscribe(self, *channels: str) -> object:
        """Subscribe to every channel, acknowledged by later events."""

    def get_message(self, *, timeout: float) -> Event | None:
        """Return the next event, None once `timeout` passes without one."""

    def ping(self, message: str) -> object:
        """Ask Redis to echo `message` on the subscription connection."""

    def close(self) -> None:
        """Release the subscription connection."""


class AsyncPubSub(Protocol):
    """The asynchronous Pub/Sub connection of one subscription."""

    def subscribe(self, *channels: str) -> Awaitable[object]:
        """Subscribe to every channel, acknowledged by later events."""

    def unsubscribe(self, *channels: str) -> Awaitable[object]:
        """Unsubscribe from every channel, acknowledged by later events."""

    def get_message(self, *, timeout: float) -> Awaitable[Event | None]:
        """Return the next event, None once `timeout` passes without one."""

    def ping(self, message: str) -> Awaitable[object]:
        """Ask Redis to echo `message` on the subscription connection."""

    def aclose(self) -> Awaitable[None]:
        """Release the subscription connection."""


class Reader:
    """The subscription of one blocking stream, read on the thread that serves it."""

    def __init__(
        self, pubsub: PubSub, *, probe: float, failures: AbstractContextManager[None]
    ) -> None:
        """Wrap a fresh Pub/Sub connection, pinged after `probe` idle seconds."""
        self._pubsub = pubsub
        self._failures = failures
        self._rules = Subscription(probe)

    def subscribe(self, channels: Sequence[str]) -> Iterator[Message | None]:
        """Return the messages of `channels` once Redis acknowledged every one.

        A message published during setup is kept, so the stream yields it first.
        """
        ask = self._rules.expect(channels)
        with self._failures:
            self._pubsub.subscribe(*channels)
        self._rules.sent(ask, current_clock().now())
        early: list[Message] = []
        while not isinstance(action := self._step(), Confirmed):
            if isinstance(action, Deliver):
                early.append(action.message)
        return self._messages(early)

    def _messages(self, early: list[Message]) -> Iterator[Message | None]:
        """Yield the early messages, then live ones and a None for each ping."""
        yield from early
        while True:
            action = self._step()
            if isinstance(action, Deliver):
                yield action.message
            elif action is Cue.PROBE:
                with self._failures:
                    self._pubsub.ping(_LIVENESS)
                yield None

    def _step(self) -> Action:
        """Read once and return what the rules make of it, raising once lost."""
        clock = current_clock()
        with self._failures:
            event = self._pubsub.get_message(timeout=self._rules.wait(clock.now()))
        action = self._rules.feed(event, clock.now())
        if isinstance(action, Lose):
            raise BrokerConnectionError(action.reason)
        return action


class RedisFeed(BrokerFeed):
    """The hub feed of one loop, a single Pub/Sub connection over all its topics.

    Commands go out in order under one lock, so their acknowledgements come in order.
    """

    def __init__(
        self,
        pubsub: AsyncPubSub,
        channel: Callable[[str], str],
        *,
        probe: float,
        failures: AbstractContextManager[None],
    ) -> None:
        """Wrap a fresh Pub/Sub connection, pinged after `probe` idle seconds."""
        self._pubsub = pubsub
        self._channel = channel
        self._failures = failures
        self._rules = Subscription(probe)
        self._sending = asyncio.Lock()
        self._started = asyncio.Event()
        self._closed = False
        self._confirming: dict[Ask, asyncio.Future[None]] = {}

    @override
    async def listen(self, topics: Sequence[str]) -> None:
        """Subscribe the topic channels and wait for every acknowledgement."""
        channels = [self._channel(topic) for topic in topics]
        async with self._sending:
            if self._closed:
                raise BrokerConnectionError(_CLOSED)
            ask = self._rules.expect(channels)
            confirmed = asyncio.get_running_loop().create_future()
            confirmed.add_done_callback(retrieved)
            self._confirming[ask] = confirmed
            with self._failures:
                await self._pubsub.subscribe(*channels)
            due = self._rules.sent(ask, current_clock().now())
        self._started.set()
        timer = current_clock().call_at(
            asyncio.get_running_loop(), due, self._overdue, due
        )
        try:
            await confirmed
        finally:
            timer.cancel()

    def _overdue(self, due: float) -> None:
        """Lose the feed at the instant `due`, though a long read is still open."""
        lost = self._rules.check(due)
        if lost is not None:
            self._fail(BrokerConnectionError(lost.reason))

    @override
    async def unlisten(self, topics: Sequence[str]) -> None:
        """Unsubscribe the topic channels, their acknowledgements read as answers."""
        channels = [self._channel(topic) for topic in topics]
        async with self._sending:
            if self._closed:
                return
            with self._failures:
                await self._pubsub.unsubscribe(*channels)

    @override
    async def receive(self) -> Sequence[Message]:
        """Return the next message, none at a ping, once a first subscribe went out."""
        await self._started.wait()
        try:
            return await self._next()
        except BrokerConnectionError as error:
            self._fail(error)
            raise

    async def _next(self) -> Sequence[Message]:
        """Read until the rules answer with a message or a ping, raising once lost."""
        while True:
            clock = current_clock()
            # A read of no length ends before the loop looks at what the socket holds.
            wait = max(self._rules.wait(clock.now()), _LEAST_READ)
            with self._failures:
                event = await self._pubsub.get_message(timeout=wait)
            action = self._rules.feed(event, clock.now())
            match action:
                case Deliver(message):
                    return (message,)
                case Lose(reason):
                    raise BrokerConnectionError(reason)
                case Confirmed(ask):
                    wake(self._confirming.pop(ask, None))
                case Cue.PROBE:
                    with self._failures:
                        await self._pubsub.ping(_LIVENESS)
                    return ()

    def _fail(self, error: BrokerConnectionError) -> None:
        """Fail every subscribe that still waits for its acknowledgements."""
        for confirmed in self._confirming.values():
            if not confirmed.done():
                confirmed.set_exception(error)
        self._confirming.clear()

    @override
    async def aclose(self) -> None:
        """Fail the subscribes still waiting and release the connection.

        The release waits for a command in flight, which may still be opening it.
        """
        self._closed = True
        self._fail(BrokerConnectionError(_CLOSED))
        async with self._sending:
            await self._pubsub.aclose()


__all__ = ["AsyncPubSub", "PubSub", "Reader", "RedisFeed"]
