"""The per-loop fan-out of a broker, one multiplexed subscription every stream shares.

Each loop asks its broker for a topic only while a stream reads it, decoding once.
"""

import asyncio
import logging
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Coroutine, Sequence
from contextlib import asynccontextmanager, suppress
from functools import partial
from typing import Final, NamedTuple, NoReturn
from weakref import WeakKeyDictionary

from next.caches import FORK, lock

from .errors import BrokerConnectionError
from .messages import Message, validate_topics


logger = logging.getLogger(__name__)

_CLOSED: Final = "The realtime broker closed, so its streams have to reconnect."
_FAILED: Final = "The realtime broker subscription failed, so its streams reconnect."


class BrokerFeed(ABC):
    """The one multiplexed broker subscription the hub of an event loop reads.

    Only the hub's reader task calls `receive`, any task may call the other methods.
    """

    @abstractmethod
    async def listen(self, topics: Sequence[str]) -> None:
        """Start receiving `topics`, returning once the broker confirmed every one."""

    @abstractmethod
    async def unlisten(self, topics: Sequence[str]) -> None:
        """Stop receiving `topics`, which no stream of the loop reads any more."""

    @abstractmethod
    async def receive(self) -> Sequence[Message]:
        """Return the next messages, none at a liveness tick, raising once lost.

        A lost subscription raises `BrokerConnectionError`, as messages may be missing.
        """

    @abstractmethod
    async def aclose(self) -> None:
        """Release the subscription, failing any `listen` still waiting."""


type Dropped = Callable[[Message, int], None]
"""Report a message that `count` full inboxes dropped their oldest message for."""


class Inbox:
    """One stream's bounded queue of the messages the hub fans out to it.

    A full inbox drops its oldest message, so a numbered stream shows the client a gap.
    """

    __slots__ = ("_error", "_queue", "_size", "_wake")

    def __init__(self, size: int) -> None:
        """Hold at most `size` messages."""
        self._size = size
        self._queue: deque[Message] = deque()
        self._wake = asyncio.Event()
        self._error: BaseException | None = None

    def put(self, message: Message) -> bool:
        """Queue a message, False when the oldest one was dropped for it."""
        kept = len(self._queue) < self._size
        if not kept:
            self._queue.popleft()
        self._queue.append(message)
        self._wake.set()
        return kept

    def fail(self, error: BaseException) -> None:
        """End the stream with `error` once the queued messages are read."""
        if self._error is None:
            self._error = error
        self._wake.set()

    async def get(self, wait: float) -> Message | None:
        """Return the oldest message, None once `wait` passes without one."""
        if not self._queue:
            self._raise()
            self._wake.clear()
            try:
                async with asyncio.timeout(wait):
                    await self._wake.wait()
            except TimeoutError:
                return None
            if not self._queue:
                self._raise()
        return self._queue.popleft()

    def _raise(self) -> None:
        if self._error is not None:
            raise self._error


class _Live(NamedTuple):
    """The open feed of a hub and the task that reads it."""

    feed: BrokerFeed
    reader: "asyncio.Task[NoReturn]"


class Hub:
    """Fan the messages of one feed out to every stream of one event loop."""

    def __init__(
        self, open_feed: Callable[[float], BrokerFeed], *, size: int, dropped: Dropped
    ) -> None:
        """Hold the feed factory without opening it, the first stream opens it."""
        self._open_feed = open_feed
        self._size = size
        self._dropped = dropped
        self._live: _Live | None = None
        self._inboxes: dict[str, set[Inbox]] = {}
        self._listening: dict[str, asyncio.Task[None]] = {}
        self._chores: set[asyncio.Task[None]] = set()

    @property
    def topics(self) -> frozenset[str]:
        """Return the topics some stream of the loop reads now."""
        return frozenset(self._inboxes)

    @asynccontextmanager
    async def subscription(
        self, topics: Sequence[str], *, wait: float
    ) -> AsyncGenerator[AsyncIterator[Message | None]]:
        """Read `topics` until the block exits, None after `wait` seconds without one.

        The block opens once the broker confirmed every topic, so nothing is missed.
        """
        selected = validate_topics(topics, at_least_one=True)
        inbox = Inbox(self._size)
        feed = self._ensure(wait)
        fresh = [topic for topic in selected if topic not in self._inboxes]
        for topic in selected:
            self._inboxes.setdefault(topic, set()).add(inbox)
        try:
            if fresh:
                task = asyncio.ensure_future(self._listen(feed, fresh))
                task.add_done_callback(_retrieved)
                for topic in fresh:
                    self._listening[topic] = task
            pending = {self._listening[t] for t in selected if t in self._listening}
            for waiting in pending:
                await asyncio.shield(waiting)
            yield self._messages(inbox, wait)
        finally:
            self._leave(feed, selected, inbox)

    async def _listen(self, feed: BrokerFeed, topics: Sequence[str]) -> None:
        """Confirm new topics on the feed, failing the hub when the feed refuses."""
        try:
            await feed.listen(topics)
        except (BrokerConnectionError, asyncio.CancelledError) as error:
            self._fail(feed, _broker_error(error))
            raise
        except Exception as error:
            failure = _broker_error(error)
            self._fail(feed, failure)
            raise failure from error
        finally:
            current = asyncio.current_task()
            self._listening = {
                topic: task
                for topic, task in self._listening.items()
                if task is not current
            }

    async def _messages(
        self, inbox: Inbox, wait: float
    ) -> AsyncIterator[Message | None]:
        while True:
            yield await inbox.get(wait)

    def _ensure(self, probe: float) -> BrokerFeed:
        """Return the open feed, opening it and starting its reader if there is none."""
        live = self._live
        if live is None:
            feed = self._open_feed(probe)
            reader = asyncio.ensure_future(self._read(feed))
            reader.add_done_callback(partial(self._read_ended, feed))
            live = self._live = _Live(feed, reader)
        return live.feed

    async def _read(self, feed: BrokerFeed) -> NoReturn:
        """Dispatch every message the feed delivers until it fails or closes."""
        while True:
            for message in await feed.receive():
                self._dispatch(message)

    def _read_ended(self, feed: BrokerFeed, reader: "asyncio.Task[NoReturn]") -> None:
        """Fail the hub on a reader that raised, a cancelled one having retired."""
        if not reader.cancelled():
            self._fail(feed, _broker_error(reader.exception()))

    def _dispatch(self, message: Message) -> None:
        """Queue one message on every inbox of its topic, reporting the drops."""
        inboxes = self._inboxes.get(message.topic)
        if not inboxes:
            return
        dropped = sum(1 for inbox in inboxes if not inbox.put(message))
        if dropped:
            self._dropped(message, dropped)

    def _leave(self, feed: BrokerFeed, topics: Sequence[str], inbox: Inbox) -> None:
        """Forget a stream's inbox and unlisten the topics nothing reads any more."""
        idle: list[str] = []
        for topic in topics:
            inboxes = self._inboxes.get(topic)
            if inboxes is None:
                continue
            inboxes.discard(inbox)
            if not inboxes:
                del self._inboxes[topic]
                idle.append(topic)
        live = self._live
        if not idle or live is None or live.feed is not feed:
            return
        if self._inboxes:
            self._chore(self._unlisten(feed, idle))
        else:
            self._retire(live)

    def _retire(self, live: "_Live") -> None:
        """Close a feed nothing reads any more, so an idle loop holds no connection."""
        self._live = None
        live.reader.cancel()
        self._chore(_closed(live.feed))

    async def _unlisten(self, feed: BrokerFeed, topics: Sequence[str]) -> None:
        """Stop the feed on idle topics, a failure left to the reader to notice."""
        try:
            await feed.unlisten(topics)
        except Exception:
            logger.warning("Could not unlisten realtime topics", exc_info=True)

    def _chore(self, work: Coroutine[object, object, None]) -> None:
        """Run cleanup no stream waits for, kept referenced until it finishes."""
        task = asyncio.ensure_future(work)
        self._chores.add(task)
        task.add_done_callback(self._chores.discard)

    def _fail(self, feed: BrokerFeed, error: BaseException) -> None:
        """End every stream of a failed feed and close it, the next stream reopens."""
        live = self._live
        if live is None or live.feed is not feed:
            return
        for inboxes in self._inboxes.values():
            for inbox in inboxes:
                inbox.fail(error)
        self._inboxes.clear()
        self._retire(live)

    async def aclose(self) -> None:
        """End every stream with a broker error and close the feed, on its loop."""
        live = self._live
        if live is not None:
            self._fail(live.feed, BrokerConnectionError(_CLOSED))
            with suppress(asyncio.CancelledError):
                await live.reader
        if self._chores:
            await asyncio.gather(*self._chores, return_exceptions=True)


def _retrieved(task: asyncio.Task[None]) -> None:
    """Mark a listen's failure as seen, which every stream waiting on it re-raises."""
    if not task.cancelled():
        task.exception()


def _broker_error(error: BaseException | None) -> BrokerConnectionError:
    """Return a feed failure as the broker error every stream ends with."""
    if isinstance(error, BrokerConnectionError):
        return error
    logger.error("The realtime broker feed failed", exc_info=error)
    failure = BrokerConnectionError(_FAILED)
    failure.__cause__ = error
    return failure


async def _closed(feed: BrokerFeed) -> None:
    """Close a feed, logging a failure that nothing waits for."""
    try:
        await feed.aclose()
    except Exception:
        logger.warning("Could not close a realtime broker feed", exc_info=True)


class Hubs:
    """The hub of each event loop one broker serves, dropped with its loop or a fork."""

    __slots__ = ("__weakref__", "_dropped", "_hubs", "_lock", "_open_feed", "_size")

    def __init__(
        self, open_feed: Callable[[float], BrokerFeed], *, size: int, dropped: Dropped
    ) -> None:
        """Build hubs on demand that open feeds with `open_feed`."""
        self._open_feed = open_feed
        self._size = size
        self._dropped = dropped
        self._lock = lock()
        self._hubs: WeakKeyDictionary[asyncio.AbstractEventLoop, Hub] = (
            WeakKeyDictionary()
        )
        FORK.attach(self.forget)

    def get(self) -> Hub:
        """Return the hub of the running event loop, built on first use."""
        loop = asyncio.get_running_loop()
        with self._lock:
            hub = self._hubs.get(loop)
            if hub is None:
                hub = self._hubs[loop] = Hub(
                    self._open_feed, size=self._size, dropped=self._dropped
                )
        return hub

    def forget(self) -> None:
        """Drop the hubs a forked child inherits from its parent's loops."""
        self._lock = lock()
        self._hubs = WeakKeyDictionary()

    def _take(self) -> list[tuple[asyncio.AbstractEventLoop, Hub]]:
        with self._lock:
            hubs = list(self._hubs.items())
            self._hubs.clear()
        return hubs

    async def aclose(self) -> None:
        """Close the running loop's hub here and the others on their own loops."""
        running = asyncio.get_running_loop()
        for loop, hub in self._take():
            if loop is running:
                await hub.aclose()
            elif loop.is_running():
                asyncio.run_coroutine_threadsafe(hub.aclose(), loop)

    def close(self) -> None:
        """Close every hub on its own loop, from any thread."""
        for loop, hub in self._take():
            if loop.is_running():
                asyncio.run_coroutine_threadsafe(hub.aclose(), loop)


__all__ = ["BrokerFeed", "Dropped", "Hub", "Hubs", "Inbox"]
