"""The per-loop fan-out of a broker, one multiplexed subscription every stream shares.

Each loop asks its broker for a topic only while a stream reads it, decoding once.
"""

import asyncio
import logging
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Coroutine, Sequence
from concurrent.futures import Future, wait
from contextlib import asynccontextmanager, suppress
from functools import partial
from typing import Final, NamedTuple, NoReturn, Protocol

from next.bridge.workers import shared_pool
from next.caches import FORK, lock

from .errors import BrokerConnectionError
from .limits import CLOSE_TIMEOUT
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
            await asyncio.wait((live.reader,))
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


_LOST: Final = (
    "The realtime resources of %r were dropped unclosed, as the loop closed without "
    "shutting its async generators down."
)


class Closable(Protocol):
    """A resource of one event loop, released by awaiting `aclose` on that loop."""

    async def aclose(self) -> None:
        """Release the resource on its loop."""


class _Held[V: Closable](NamedTuple):
    """A resource and the async generator whose end closes it on its loop."""

    value: V
    keeper: AsyncGenerator[None]


class PerLoop[V: Closable]:
    """The resource of each event loop, built on first use and closed on its own loop.

    A loop that shuts its async generators down, as `asyncio.run` does, closes it too.
    """

    __slots__ = ("__weakref__", "_build", "_held", "_lock")

    def __init__(self, build: Callable[[], V]) -> None:
        """Build each loop's resource with `build`, on that loop."""
        self._build = build
        self.forget()
        FORK.attach(self.forget)

    def get(self) -> V:
        """Return the running loop's resource, building it on first use.

        A build drops the resources of loops closed without a shutdown, as a warning.
        """
        loop = asyncio.get_running_loop()
        with self._lock:
            held = self._held.get(loop)
            if held is None:
                for gone in [known for known in self._held if known.is_closed()]:
                    logger.warning(_LOST, gone)
                    del self._held[gone]
                value = self._build()
                held = self._held[loop] = _Held(value, self._keep(value))
                _start(held.keeper)
        return held.value

    def loops(self) -> tuple[asyncio.AbstractEventLoop, ...]:
        """Return the loops that hold a resource now."""
        with self._lock:
            return tuple(self._held)

    def forget(self) -> None:
        """Drop the resources a forked child inherits from its parent's loops."""
        self._lock = lock()
        self._held: dict[asyncio.AbstractEventLoop, _Held[V]] = {}

    async def aclose(self) -> None:
        """Close the running loop's resource here and wait for the others on theirs."""
        running = asyncio.get_running_loop()
        own: AsyncGenerator[None] | None = None
        pending: list[Future[None]] = []
        for loop, keeper in self._take():
            if loop is running:
                own = keeper
            elif (closing := _close_on(loop, keeper)) is not None:
                pending.append(closing)
        if own is not None:
            await _finish(own)
        if pending:
            await shared_pool.offload(_settle, pending)

    def close(self) -> None:
        """Close every resource on its loop, waiting unless this thread runs a loop.

        A loop of this thread runs the close only once the caller returns to it.
        """
        pending = [
            closing
            for loop, keeper in self._take()
            if (closing := _close_on(loop, keeper)) is not None
        ]
        if pending and not _in_loop():
            _settle(pending)

    def _take(self) -> list[tuple[asyncio.AbstractEventLoop, AsyncGenerator[None]]]:
        """Forget every loop's resource, returning the keepers that close them."""
        with self._lock:
            taken = [(loop, held.keeper) for loop, held in self._held.items()]
            self._held.clear()
        return taken

    async def _keep(self, value: V) -> AsyncGenerator[None]:
        """Hold `value` until a close or its loop's shutdown ends the generator."""
        try:
            yield
        finally:
            loop = asyncio.get_running_loop()
            with self._lock:
                held = self._held.get(loop)
                if held is not None and held.value is value:
                    del self._held[loop]
            await _released(value)


def _start(keeper: AsyncGenerator[None]) -> None:
    """Run `keeper` to its first yield now, so the running loop owns and closes it."""
    step = keeper.asend(None)
    with suppress(StopIteration):
        step.send(None)


async def _finish(keeper: AsyncGenerator[None]) -> None:
    """End `keeper`, which closes its resource, on the loop the call runs on."""
    await keeper.aclose()


async def _released(value: Closable) -> None:
    """Close one resource, logging a failure that nothing waits for."""
    try:
        await value.aclose()
    except Exception:
        logger.warning("Could not close a realtime resource of a loop", exc_info=True)


def _close_on(
    loop: asyncio.AbstractEventLoop, keeper: AsyncGenerator[None]
) -> Future[None] | None:
    """Start ending `keeper` on its running loop and return the future of that close.

    An idle loop belongs to the thread that runs it, so its shutdown ends the keeper.
    """
    if loop.is_closed():
        logger.warning(_LOST, loop)
        return None
    if not loop.is_running():
        return None
    closing = _finish(keeper)
    try:
        return asyncio.run_coroutine_threadsafe(closing, loop)
    except RuntimeError:
        closing.close()
        logger.warning(_LOST, loop)
        return None


def _settle(pending: list[Future[None]]) -> None:
    """Wait up to `CLOSE_TIMEOUT` for the closes, logging each that failed or lags."""
    finished, late = wait(pending, timeout=CLOSE_TIMEOUT)
    for future in finished:
        error = asyncio.CancelledError() if future.cancelled() else future.exception()
        if error is not None:
            logger.warning(
                "Could not close a realtime resource of a loop", exc_info=error
            )
    if late:
        logger.warning(
            "%d realtime loop resources did not close within %s seconds.",
            len(late),
            CLOSE_TIMEOUT,
        )


def _in_loop() -> bool:
    """Whether this thread runs an event loop now."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


__all__ = ["BrokerFeed", "Closable", "Dropped", "Hub", "Inbox", "PerLoop"]
