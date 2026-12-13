"""Redis Pub/Sub subscriptions, confirmed before use and probed while they idle."""

import asyncio
import json
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from typing import Any, Protocol, override

from next.realtime.errors import BrokerConnectionError
from next.realtime.hub import BrokerFeed
from next.realtime.messages import Message


logger = logging.getLogger(__name__)

_SUBSCRIBE_TIMEOUT = 5.0
_LIVENESS = "next-realtime-liveness"
_UNCONFIRMED = "Redis did not confirm the subscription in time."
_CLOSED = "The Redis feed closed before Redis confirmed the subscription."

type Event = Mapping[str, Any]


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


def decode_message(payload: object) -> Message | None:
    """Decode one published payload, logging and skipping a malformed one."""
    try:
        decoded = json.loads(payload) if isinstance(payload, str | bytes) else None
        message = Message.from_dict(decoded) if isinstance(decoded, dict) else None
    except (TypeError, ValueError):
        message = None
    if message is None:
        logger.warning("Skipped a malformed realtime message from Redis.")
    return message


def event_message(event: Event) -> Message | None:
    """Decode a published frame and treat a fresh acknowledgement as reconnect."""
    kind = event.get("type")
    if kind == "subscribe":
        msg = "Redis reconnected a subscription, so messages may have been lost."
        raise BrokerConnectionError(msg)
    if kind != "message":
        return None
    return decode_message(event.get("data"))


class Confirmation:
    """Tick off the acknowledgements of new channels before a shared deadline.

    A message published during setup is kept, so the stream yields it first.
    """

    def __init__(self, channels: Iterable[str]) -> None:
        """Wait for every channel, the deadline starting now."""
        self.waiting = set(channels)
        self.buffered: list[Message] = []
        self._deadline = time.monotonic() + _SUBSCRIBE_TIMEOUT

    def remaining(self) -> float:
        """Return the seconds left to wait, failing once the deadline passed."""
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise BrokerConnectionError(_UNCONFIRMED)
        return left

    def feed(self, event: Event | None) -> None:
        """Tick off one acknowledgement or keep a message that arrived meanwhile."""
        if event is None:
            return
        if event.get("type") == "subscribe":
            self.waiting.discard(event.get("channel", ""))
            return
        message = event_message(event)
        if message is not None:
            self.buffered.append(message)


def confirm(pubsub: PubSub, channels: Iterable[str]) -> list[Message]:
    """Consume every subscribe acknowledgement, keeping the messages seen meanwhile."""
    confirmation = Confirmation(channels)
    while confirmation.waiting:
        confirmation.feed(pubsub.get_message(timeout=confirmation.remaining()))
    return confirmation.buffered


class Watch:
    """Track the heartbeat deadline and the liveness probe of one subscription."""

    def __init__(self, timeout: float) -> None:
        """Start the heartbeat deadline `timeout` seconds from now."""
        self.timeout = timeout
        self.deadline = time.monotonic() + timeout
        self.probing = False

    def remaining(self) -> float:
        """Return the seconds left before the next heartbeat is due."""
        return self.deadline - time.monotonic()

    def expire(self) -> None:
        """Start a liveness probe, failing when the previous one went unanswered."""
        if self.probing:
            msg = "Redis stopped answering on a subscription connection."
            raise BrokerConnectionError(msg)
        self.probing = True
        self.deadline = time.monotonic() + self.timeout

    def answered(self, *, delivered: bool) -> None:
        """Record a frame from Redis and restart the heartbeat after a message."""
        self.probing = False
        if delivered:
            self.deadline = time.monotonic() + self.timeout


def messages(
    pubsub: PubSub,
    buffered: list[Message],
    wait_seconds: float,
    failures: AbstractContextManager[None],
) -> Iterator[Message | None]:
    """Yield the buffered messages, then live ones and a None for each heartbeat."""
    yield from buffered
    watch = Watch(wait_seconds)
    while True:
        with failures:
            event = pubsub.get_message(timeout=max(watch.remaining(), 0.0))
        if event is not None:
            message = event_message(event)
            watch.answered(delivered=message is not None)
            if message is not None:
                yield message
        elif watch.remaining() <= 0:
            watch.expire()
            with failures:
                pubsub.ping(_LIVENESS)
            yield None


class RedisFeed(BrokerFeed):
    """The hub feed of one loop, a single Pub/Sub connection over all its topics.

    Commands go out in order under one lock, a stray acknowledgement means reconnect.
    """

    def __init__(
        self,
        pubsub: AsyncPubSub,
        channel: Callable[[str], str],
        *,
        probe: float,
        failures: AbstractContextManager[None],
    ) -> None:
        """Wrap a fresh Pub/Sub connection, probed after `probe` idle seconds."""
        self._pubsub = pubsub
        self._channel = channel
        self._failures = failures
        self._watch = Watch(probe)
        self._sending = asyncio.Lock()
        self._started = asyncio.Event()
        self._closed = False
        self._confirming: dict[str, deque[asyncio.Future[None]]] = {}

    @override
    async def listen(self, topics: Sequence[str]) -> None:
        """Subscribe the topic channels and wait for every acknowledgement.

        Each way out settles the acknowledgements, so none fails later unread.
        """
        channels = [self._channel(topic) for topic in topics]
        loop = asyncio.get_running_loop()
        waiting: list[asyncio.Future[None]] = []
        for channel in channels:
            confirmed = loop.create_future()
            self._confirming.setdefault(channel, deque()).append(confirmed)
            waiting.append(confirmed)
        try:
            async with self._sending:
                if self._closed:
                    raise BrokerConnectionError(_CLOSED)
                with self._failures:
                    await self._pubsub.subscribe(*channels)
            self._started.set()
            await self._confirmed(waiting)
        finally:
            _settle(waiting)

    async def _confirmed(self, waiting: Sequence[asyncio.Future[None]]) -> None:
        """Wait for the acknowledgements, failing once `_SUBSCRIBE_TIMEOUT` passed."""
        try:
            async with asyncio.timeout(_SUBSCRIBE_TIMEOUT):
                await asyncio.gather(*waiting)
        except TimeoutError as exc:
            raise BrokerConnectionError(_UNCONFIRMED) from exc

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
        """Return the next message, none at a probe, once a first subscribe went out."""
        await self._started.wait()
        watch = self._watch
        while True:
            with self._failures:
                event = await self._pubsub.get_message(
                    timeout=max(watch.remaining(), 0.0)
                )
            if event is None:
                if watch.remaining() <= 0:
                    watch.expire()
                    with self._failures:
                        await self._pubsub.ping(_LIVENESS)
                    return ()
                continue
            if event.get("type") == "subscribe":
                self._confirm(event.get("channel", ""))
                watch.answered(delivered=False)
                continue
            message = event_message(event)
            watch.answered(delivered=message is not None)
            if message is not None:
                return (message,)

    def _confirm(self, channel: str) -> None:
        """Resolve the oldest subscribe of a channel, failing on an unasked one."""
        waiting = self._confirming.get(channel)
        if not waiting:
            msg = "Redis reconnected a subscription, so messages may have been lost."
            raise BrokerConnectionError(msg)
        confirmed = waiting.popleft()
        if not waiting:
            del self._confirming[channel]
        if not confirmed.done():
            confirmed.set_result(None)

    @override
    async def aclose(self) -> None:
        """Fail the subscribes still waiting and release the connection.

        The release waits for a command in flight, which may still be opening it.
        """
        self._closed = True
        closed = BrokerConnectionError(_CLOSED)
        for waiting in self._confirming.values():
            for confirmed in waiting:
                if not confirmed.done():
                    confirmed.set_exception(closed)
        self._confirming.clear()
        async with self._sending:
            await self._pubsub.aclose()


def _settle(waiting: Sequence[asyncio.Future[None]]) -> None:
    """Cancel the acknowledgements still pending and mark the failed ones as read."""
    for confirmed in waiting:
        if not confirmed.cancel() and not confirmed.cancelled():
            confirmed.exception()


__all__ = [
    "AsyncPubSub",
    "Confirmation",
    "Event",
    "PubSub",
    "RedisFeed",
    "Watch",
    "confirm",
    "decode_message",
    "event_message",
    "messages",
]
