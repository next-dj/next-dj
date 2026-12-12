"""Broker contracts and the process-local in-memory implementation."""

import asyncio
import enum
import itertools
import json
import math
import secrets
import threading
import time
from abc import ABC, abstractmethod
from collections import defaultdict, deque
from collections.abc import (
    AsyncIterator,
    Callable,
    Generator,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import (
    AbstractAsyncContextManager,
    AbstractContextManager,
    contextmanager,
)
from typing import Final, NamedTuple, Protocol, TypeGuard, override

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.checks import CheckMessage

from next.caches import lock, rlock
from next.conf.checks import errors_for_unknown_keys
from next.conf.merge import FROZEN_DEFAULTS
from next.conf.shapes import is_int, require
from next.partial.envelope import Envelope

from .codes import E_REALTIME_BROKER_QUEUE_SIZE_INVALID
from .errors import BrokerConnectionError
from .hub import BrokerFeed, Hub, PerLoop
from .lifecycle import apublished, log_failures, published
from .messages import Message, Position, validate_topic, validate_topics
from .replay import INCOMPLETE, Replay, replay_after, replay_window
from .roster import (
    Member,
    Presence,
    PresenceWindow,
    Scheduler,
    encode_member,
    presence_envelope,
)
from .signals import message_dropped


_NEVER_PUBLISHED = Position(epoch="", seq=0)
_QUEUE_SIZE: Final[int] = FROZEN_DEFAULTS["REALTIME"]["BROKER"]["OPTIONS"]["QUEUE_SIZE"]
_MEMORY_OPTIONS: Final = frozenset({"QUEUE_SIZE"})
_CLOSED: Final = "The memory broker closed, so its subscribers have to reconnect."
_BEHIND: Final = "An event loop fell a whole queue behind the memory broker."
BROKER_OPTIONS: Final = "NEXT_FRAMEWORK['REALTIME']['BROKER']['OPTIONS']"
"""The setting path the option checks of every built-in broker report against."""


def valid_queue_size(value: object) -> TypeGuard[int]:
    """Whether a `QUEUE_SIZE` option is a positive whole number of messages."""
    return is_int(value) and value >= 1


def valid_broker_options(value: object) -> TypeGuard[Mapping[str, object] | None]:
    """Whether a broker `OPTIONS` value is a mapping, or None for no options."""
    return value is None or isinstance(value, Mapping)


def queue_size_errors(options: Mapping[str, object]) -> list[CheckMessage]:
    """Report a `QUEUE_SIZE` option that is no positive whole number of messages."""
    if valid_queue_size(options.get("QUEUE_SIZE", _QUEUE_SIZE)):
        return []
    return [
        E_REALTIME_BROKER_QUEUE_SIZE_INVALID.emit(
            f"{BROKER_OPTIONS}['QUEUE_SIZE'] must be a positive integer.", obj=settings
        )
    ]


class BrokerBackend(ABC):
    """Fans published envelopes out to subscribers of one or more topics.

    Asynchronous streams read through the hub of their event loop, fed by `open_feed`.
    """

    def __init__(self, config: Mapping[str, object] | None = None) -> None:
        """Read backend options from its settings entry, `QUEUE_SIZE` among them."""
        options = None if config is None else config.get("OPTIONS")
        held = require(BROKER_OPTIONS, options, valid_broker_options, "a mapping")
        self.options: Mapping[str, object] = {} if held is None else held
        self.queue_size = require(
            f"{BROKER_OPTIONS}['QUEUE_SIZE']",
            self.options.get("QUEUE_SIZE", _QUEUE_SIZE),
            valid_queue_size,
            "a positive whole number of messages",
        )
        self.hubs: PerLoop[Hub] = PerLoop(self._hub)

    def _hub(self) -> Hub:
        """Build the hub of the running loop, whose feed opens with its first stream."""
        return Hub(self.open_feed, size=self.queue_size, dropped=self.dropped)

    @classmethod
    def check_options(cls, options: Mapping[str, object]) -> list[CheckMessage]:
        """Return the system check messages for the `OPTIONS` this backend reads."""
        return queue_size_errors(options)

    @classmethod
    def check_deployment(cls, options: Mapping[str, object]) -> list[CheckMessage]:
        """Return the `check --deploy` messages for the `OPTIONS` this backend reads."""
        del options
        return []

    def validate_publication(self, topic: str, envelope: object) -> Envelope:
        """Check the topic name and envelope type before a broker numbers anything."""
        validate_topic(topic)
        if not isinstance(envelope, Envelope):
            msg = "BrokerBackend.publish() requires a partial Envelope."
            raise TypeError(msg)
        return envelope

    @abstractmethod
    def publish(self, topic: str, envelope: Envelope, *, gap: int = 0) -> Message:
        """Publish an envelope and return its broker-assigned message.

        `gap` numbers the message that many past the next sequence, for lost publishes.
        """

    @abstractmethod
    async def apublish(
        self, topic: str, envelope: Envelope, *, gap: int = 0
    ) -> Message:
        """Publish an envelope through the asynchronous backend API."""

    def broadcast(self, topic: str, envelope: Envelope) -> Message:
        """Deliver an envelope to live subscribers only, unnumbered and never logged.

        Presence snapshots need it, so a broker that keeps presence overrides it.
        """
        msg = f"{type(self).__qualname__} has no unnumbered fan-out for broadcast()."
        raise NotImplementedError(msg)

    @abstractmethod
    def subscribe(
        self, topics: Sequence[str], *, timeout: float
    ) -> AbstractContextManager[Iterator[Message | None]]:
        """Subscribe until the context exits, yielding `None` on timeout."""

    def asubscribe(
        self, topics: Sequence[str], *, timeout: float
    ) -> AbstractAsyncContextManager[AsyncIterator[Message | None]]:
        """Subscribe through the running loop's hub until the context exits."""
        selected = validate_topics(topics, at_least_one=True)
        return self.hubs.get().subscription(selected, wait=timeout)

    def open_feed(self, probe: float) -> BrokerFeed:
        """Open the multiplexed subscription the hub of the running loop reads.

        `probe` is the idle time after which the feed checks the broker still answers.
        """
        msg = f"{type(self).__qualname__} opens no feed, so it overrides asubscribe()."
        raise NotImplementedError(msg)

    def dropped(self, message: Message, count: int) -> None:
        """Send `message_dropped` for a message `count` full queues made room for."""
        responses = message_dropped.send_robust(
            sender=type(self), topic=message.topic, message=message, count=count
        )
        log_failures("message_dropped", responses, "topic", message.topic)

    @abstractmethod
    def positions(self, topics: Sequence[str]) -> dict[str, Position]:
        """Return the latest position of every topic in one batched read."""

    @abstractmethod
    async def apositions(self, topics: Sequence[str]) -> dict[str, Position]:
        """Return the latest topic positions through the asynchronous API."""

    def close(self) -> None:
        """Release connections and threads held by the backend, its hubs too."""
        self.hubs.close()

    async def aclose(self) -> None:
        """Release backend resources from an event loop, `close` run on the pool."""
        await self.hubs.aclose()
        await sync_to_async(self.close, thread_sensitive=False)()


class _Queued(enum.Enum):
    """What enqueueing one message did to a subscriber."""

    KEPT = "kept"
    DROPPED = "dropped"
    GONE = "gone"


class _Subscriber(Protocol):
    def enqueue(self, message: Message) -> _Queued: ...

    def close(self, reason: str) -> None: ...


class _Logged(NamedTuple):
    """The latest position of a topic and the broker-clock moment it was published."""

    position: Position
    at: float


class _Entry(NamedTuple):
    """A logged message and the broker-clock moment it was published."""

    message: Message
    at: float


class _SyncSubscriber:
    """The bounded queue a blocking stream reads, dropping its oldest when full."""

    def __init__(self, size: int) -> None:
        self.size = size
        self.queue: deque[Message] = deque(maxlen=size)
        self.condition = threading.Condition()
        self.closed: str | None = None

    def enqueue(self, message: Message) -> _Queued:
        """Buffer one message and wake the reader, dropping the oldest when full.

        It calls the lock methods the condition binds, as its `with` runs Python frames.
        """
        condition = self.condition
        condition.acquire()
        try:
            full = len(self.queue) == self.size
            self.queue.append(message)
            condition.notify()
        finally:
            condition.release()
        return _Queued.DROPPED if full else _Queued.KEPT

    def close(self, reason: str) -> None:
        """End the stream once its queue is read."""
        with self.condition:
            self.closed = reason
            self.condition.notify()


class _Ingress:
    """The one queue a loop's hub reads from the memory broker, on any thread.

    A queue that fills up fails the feed, so the streams of a stalled loop resync.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop, size: int) -> None:
        self.loop = loop
        self.size = size
        self.queue: deque[Message] = deque()
        self.lock = lock()
        self.wake = asyncio.Event()
        self.wake_scheduled = False
        self.closed: str | None = None

    def enqueue(self, message: Message) -> _Queued:
        """Buffer one message and schedule at most one loop wakeup."""
        with self.lock:
            if self.closed is None:
                if len(self.queue) >= self.size:
                    self.closed = _BEHIND
                else:
                    self.queue.append(message)
            if self.wake_scheduled:
                return _Queued.KEPT
            self.wake_scheduled = True
        return _Queued.KEPT if self._schedule() else _Queued.GONE

    def close(self, reason: str) -> None:
        """Fail the feed once its queue is read, from any thread."""
        with self.lock:
            if self.closed is None:
                self.closed = reason
            if self.wake_scheduled:
                return
            self.wake_scheduled = True
        self._schedule()

    def _schedule(self) -> bool:
        """Wake the loop, False once it closed and nothing reads this queue again."""
        try:
            self.loop.call_soon_threadsafe(self._notify)
        except RuntimeError:
            return False
        return True

    def _notify(self) -> None:
        """Wake the hub's reader once a publisher buffered messages."""
        with self.lock:
            self.wake_scheduled = False
        self.wake.set()

    async def drain(self, wait: float) -> tuple[Message, ...]:
        """Return every buffered message, none once `wait` passes without one."""
        with self.lock:
            batch = tuple(self.queue)
            self.queue.clear()
            closed = self.closed
            self.wake.clear()
        if batch:
            return batch
        if closed is not None:
            raise BrokerConnectionError(closed)
        try:
            async with asyncio.timeout(wait):
                await self.wake.wait()
        except TimeoutError:
            return ()
        return await self.drain(0)


class _MemoryFeed(BrokerFeed):
    """The hub feed of one loop, registered as a single subscriber of its topics."""

    def __init__(self, broker: "MemoryBroker", probe: float) -> None:
        self._broker = broker
        self._probe = probe
        self._ingress = _Ingress(asyncio.get_running_loop(), broker.queue_size)

    @override
    async def listen(self, topics: Sequence[str]) -> None:
        """Register the loop for the topics, live from this call on."""
        self._broker.register(topics, self._ingress)

    @override
    async def unlisten(self, topics: Sequence[str]) -> None:
        """Unregister the loop from the topics."""
        self._broker.unregister(topics, self._ingress)

    @override
    async def receive(self) -> Sequence[Message]:
        """Return the batch publishers queued since the last call."""
        return await self._ingress.drain(self._probe)

    @override
    async def aclose(self) -> None:
        """Unregister the loop from every topic."""
        self._broker.detach(self._ingress)


class _Roster:
    """The live attendance of one topic and the earliest moment a record can expire.

    Connections sharing an encoded member are one attendee, kept in first-join order.
    """

    __slots__ = (
        "anonymous",
        "attendees",
        "holders",
        "identified",
        "prune_at",
        "published",
        "version",
    )

    def __init__(self) -> None:
        self.anonymous: dict[str, float] = {}
        self.identified: dict[str, tuple[float, str]] = {}
        self.attendees: dict[str, float] = {}
        self.holders: dict[str, set[str]] = {}
        self.prune_at = math.inf
        self.version = 0
        self.published = 0

    def __bool__(self) -> bool:
        return bool(self.anonymous or self.identified)

    def put(self, connection: str, deadline: float, identity: str | None) -> bool:
        """Store a connection under its encoded member, True when it is new or moved."""
        if identity is None:
            fresh = connection not in self.anonymous
            if fresh:
                self.remove(connection)
            self.anonymous[connection] = deadline
        else:
            previous = self.identified.get(connection)
            fresh = previous is None or previous[1] != identity
            if fresh:
                self.remove(connection)
                self.holders.setdefault(identity, set()).add(connection)
            self.identified[connection] = (deadline, identity)
            before = None if previous is None or fresh else previous[0]
            self._rescore(identity, deadline, before)
        self.prune_at = min(self.prune_at, deadline)
        return fresh

    def refresh(self, connection: str, deadline: float) -> bool:
        """Move a connection's deadline, False when it holds no record."""
        if connection in self.anonymous:
            self.anonymous[connection] = deadline
        else:
            entry = self.identified.get(connection)
            if entry is None:
                return False
            before, identity = entry
            self.identified[connection] = (deadline, identity)
            if deadline >= self.attendees[identity]:
                self.attendees[identity] = deadline
            else:
                self._rescore(identity, deadline, before)
        self.prune_at = min(self.prune_at, deadline)
        return True

    def _rescore(self, identity: str, deadline: float, before: float | None) -> None:
        """Keep an attendee's deadline the latest of its connections after one moved."""
        held = self.attendees.get(identity)
        if held is None or deadline >= held:
            self.attendees[identity] = deadline
        elif before is not None and before >= held:
            holders = self.holders[identity]
            self.attendees[identity] = max(self.identified[h][0] for h in holders)

    def snapshot(self, now: float, size: int) -> tuple[int, list[str]]:
        """Count the unexpired attendees and list the first identified ones.

        Before the earliest deadline nothing has lapsed, so no record is scanned.
        """
        if now < self.prune_at:
            listed = list(itertools.islice(self.attendees, size))
            return len(self.attendees) + len(self.anonymous), listed
        live = [
            identity for identity, deadline in self.attendees.items() if deadline > now
        ]
        unnamed = sum(1 for deadline in self.anonymous.values() if deadline > now)
        return len(live) + unnamed, live[:size]

    def remove(self, connection: str) -> bool:
        """Forget a connection, True when its attendee left with it."""
        if self.anonymous.pop(connection, None) is not None:
            return True
        entry = self.identified.pop(connection, None)
        if entry is None:
            return False
        identity = entry[1]
        holders = self.holders[identity]
        holders.discard(connection)
        if not holders:
            del self.holders[identity], self.attendees[identity]
            return True
        self.attendees[identity] = max(self.identified[h][0] for h in holders)
        return False

    def prune(self, now: float) -> bool:
        """Drop the expired connections once the earliest deadline passed."""
        if now < self.prune_at:
            return False
        expired = [
            connection
            for connection, deadline in self.anonymous.items()
            if deadline <= now
        ]
        expired.extend(
            connection
            for connection, (deadline, _) in self.identified.items()
            if deadline <= now
        )
        changed = False
        for connection in expired:
            changed = self.remove(connection) or changed
        self.prune_at = min(
            itertools.chain(
                self.anonymous.values(),
                (deadline for deadline, _ in self.identified.values()),
            ),
            default=math.inf,
        )
        return changed


class MemoryBroker(BrokerBackend, PresenceWindow):
    """Deliver messages within one process using bounded subscriber queues.

    A replay log and its position expire `REPLAY['TTL']` seconds after the last publish.
    """

    def __init__(
        self,
        config: Mapping[str, object] | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        replay: Mapping[str, object] | None = None,
        presence: Mapping[str, object] | None = None,
        schedule: Scheduler | None = None,
    ) -> None:
        """Create the broker and validate its queue size, replay and presence limits.

        `clock` times expiry and presence, while `published_at` stays the wall clock.
        """
        super().__init__(config)
        self.clock = clock
        self.replay_size, self.replay_ttl = replay_window(replay)
        self._lock = rlock()
        self._positions: dict[str, _Logged] = {}
        self._logs: defaultdict[str, deque[_Entry]] = defaultdict(self._new_log)
        self._sweep_at = -math.inf
        self._subscribers: dict[str, set[_Subscriber]] = defaultdict(set)
        self._rosters: dict[str, _Roster] = {}
        self._windows: dict[str, float] = {}
        self.keep_presence(presence, schedule, clock)

    @classmethod
    @override
    def check_options(cls, options: Mapping[str, object]) -> list[CheckMessage]:
        """Check `QUEUE_SIZE`, and unknown keys unless a subclass reads its own."""
        errors = (
            errors_for_unknown_keys(
                dict(options), allowed=_MEMORY_OPTIONS, prefix=BROKER_OPTIONS
            )
            if cls is MemoryBroker
            else []
        )
        return [*errors, *queue_size_errors(options)]

    @override
    def publish(self, topic: str, envelope: Envelope, *, gap: int = 0) -> Message:
        """Assign a topic sequence and notify all local subscribers.

        A fresh epoch starts at 1 whatever the gap, its cursors all being new anyway.
        """
        envelope = self.validate_publication(topic, envelope)
        with self._lock:
            now = self.clock()
            if now >= self._sweep_at:
                self._sweep(now)
            current = self._position(topic, now)
            position = (
                Position(secrets.token_hex(8), 1)
                if current is _NEVER_PUBLISHED
                else Position(current.epoch, current.seq + 1 + gap)
            )
            self._positions[topic] = _Logged(position, now)
            message = Message(
                topic, position.seq, envelope, time.time(), position.epoch
            )
            if self.replay_size:
                self._logs[topic].append(_Entry(message, now))
            dropped = self._fan_out(topic, message)
        if dropped:
            self.dropped(message, dropped)
        return message

    @override
    def broadcast(self, topic: str, envelope: Envelope) -> Message:
        """Notify the local subscribers without numbering or logging the envelope."""
        envelope = self.validate_publication(topic, envelope)
        with self._lock:
            message = Message(topic, 0, envelope, time.time())
            dropped = self._fan_out(topic, message)
        if dropped:
            self.dropped(message, dropped)
        return message

    def _fan_out(self, topic: str, message: Message) -> int:
        """Queue a message for every subscriber of its topic, counting the drops.

        A loop's hub is one subscriber, its own streams' drops it reports itself.
        """
        subscribers = self._subscribers.get(topic)
        if not subscribers:
            return 0
        dropped = 0
        gone: list[_Subscriber] = []
        for subscriber in tuple(subscribers):
            outcome = subscriber.enqueue(message)
            if outcome is _Queued.DROPPED:
                dropped += 1
            elif outcome is _Queued.GONE:
                gone.append(subscriber)
        for subscriber in gone:
            self.detach(subscriber)
        return dropped

    def _position(self, topic: str, now: float) -> Position:
        """Return the position of a topic, never published once a TTL passed idle."""
        entry = self._positions.get(topic)
        if entry is None or now - entry.at >= self.replay_ttl:
            return _NEVER_PUBLISHED
        return entry.position

    def _sweep(self, now: float) -> None:
        """Drop expired logs and positions at most once a TTL, on a publish."""
        ttl = self.replay_ttl
        self._positions = {
            topic: entry
            for topic, entry in self._positions.items()
            if now - entry.at < ttl
        }
        self._logs = defaultdict(
            self._new_log,
            {topic: log for topic, log in self._logs.items() if now - log[-1].at < ttl},
        )
        self._sweep_at = now + ttl

    def _new_log(self) -> deque[_Entry]:
        """Start an empty topic log bounded by `REPLAY['SIZE']`."""
        return deque(maxlen=self.replay_size)

    @override
    async def apublish(
        self, topic: str, envelope: Envelope, *, gap: int = 0
    ) -> Message:
        """Publish with the same ordering and fan-out contract as `publish`."""
        return self.publish(topic, envelope, gap=gap)

    def replay(self, topic: str, after: Position) -> Replay:
        """Return the logged messages after a cursor, incomplete on any gap.

        Only the missed tail is copied under the lock, an idle TTL restarting the epoch.
        """
        validate_topic(topic)
        if not self.replay_size:
            return INCOMPLETE
        with self._lock:
            current = self._position(topic, self.clock())
            missed = current.seq - after.seq
            if after.epoch != current.epoch or missed < 0:
                return INCOMPLETE
            log = self._logs.get(topic, ())
            if missed > len(log):
                return INCOMPLETE
            tail = [entry.message for entry in itertools.islice(reversed(log), missed)]
        tail.reverse()
        return replay_after(after, current, tail)

    async def areplay(self, topic: str, after: Position) -> Replay:
        """Replay without leaving the event loop, the log lives in this process."""
        return self.replay(topic, after)

    def join(
        self, topic: str, connection: str, member: Member | None, ttl: float
    ) -> None:
        """Record a connection and claim the window while a change is unannounced."""
        validate_topic(topic)
        encoded = encode_member(member, self.presence_limits.member_bytes)
        with self._lock:
            now = self.clock()
            roster = self._rosters.setdefault(topic, _Roster())
            pruned = roster.prune(now)
            if roster.put(connection, now + ttl, encoded) or pruned:
                roster.version += 1
            claimed = roster.version != roster.published and self._claim(topic, now)
        if claimed:
            self.schedule_presence(topic)

    def touch_all(
        self, topics: Sequence[str], connection: str, ttl: float
    ) -> tuple[str, ...]:
        """Touch a connection on every topic at once, returning those with no record."""
        return tuple(
            topic for topic in topics if not self.touch(topic, connection, ttl)
        )

    async def atouch_all(
        self, topics: Sequence[str], connection: str, ttl: float
    ) -> tuple[str, ...]:
        """Touch every topic without leaving the event loop."""
        return self.touch_all(topics, connection, ttl)

    def touch(self, topic: str, connection: str, ttl: float) -> bool:
        """Move a connection's deadline, pruning the topic's expired ones first."""
        validate_topic(topic)
        with self._lock:
            now = self.clock()
            roster = self._rosters.get(topic)
            if roster is None:
                return False
            if roster.prune(now):
                roster.version += 1
            present = roster.refresh(connection, now + ttl)
            claimed = roster.version != roster.published and self._claim(topic, now)
        if claimed:
            self.schedule_presence(topic)
        return present

    def leave(self, topic: str, connection: str) -> None:
        """Forget a connection and claim the window while a change is unannounced."""
        validate_topic(topic)
        with self._lock:
            now = self.clock()
            roster = self._rosters.get(topic)
            if roster is None:
                return
            pruned = roster.prune(now)
            if roster.remove(connection) or pruned:
                roster.version += 1
            claimed = roster.version != roster.published and self._claim(topic, now)
        if claimed:
            self.schedule_presence(topic)

    def presence(self, topic: str) -> Presence:
        """Return the unexpired attendees of a topic without pruning them.

        The members decode from their stored JSON in one call, fresh for each caller.
        """
        validate_topic(topic)
        with self._lock:
            roster = self._rosters.get(topic)
            if roster is None:
                return Presence(0)
            count, listed = roster.snapshot(self.clock(), self.presence_limits.size)
        if not listed:
            return Presence(count)
        return Presence(count, tuple(json.loads(f"[{','.join(listed)}]")))

    async def ajoin(
        self, topic: str, connection: str, member: Member | None, ttl: float
    ) -> None:
        """Join without leaving the event loop, the roster lives in this process."""
        self.join(topic, connection, member, ttl)

    async def atouch(self, topic: str, connection: str, ttl: float) -> bool:
        """Touch without leaving the event loop."""
        return self.touch(topic, connection, ttl)

    async def aleave(self, topic: str, connection: str) -> None:
        """Leave without leaving the event loop."""
        self.leave(topic, connection)

    async def apresence(self, topic: str) -> Presence:
        """Read the presence without leaving the event loop."""
        return self.presence(topic)

    def _claim(self, topic: str, now: float) -> bool:
        """Take the free window of a topic whose last change is still unannounced."""
        if now < self._windows.get(topic, -math.inf):
            return False
        self._windows[topic] = now + self.presence_limits.window
        return True

    @override
    def announce_presence(self, topic: str) -> None:
        """Release a closed window and broadcast the snapshot it coalesced."""
        message = self._announcement(topic)
        if message is not None:
            published(self, message)

    @override
    async def aannounce_presence(self, topic: str) -> None:
        """Announce from an event loop, its sync receivers run off the loop."""
        message = self._announcement(topic)
        if message is not None:
            await apublished(self, message)

    def _announcement(self, topic: str) -> Message | None:
        """Broadcast the unannounced snapshot of a topic, None once it went out.

        The read and the fan-out share the lock, so snapshots leave in change order.
        """
        with self._lock:
            if self._windows.get(topic, math.inf) <= self.clock():
                del self._windows[topic]
            roster = self._rosters.get(topic)
            if roster is None or roster.version == roster.published:
                return None
            snapshot = self.presence(topic)
            roster.published = roster.version
            if not roster:
                del self._rosters[topic]
            return self.broadcast(topic, presence_envelope(snapshot))

    @override
    def close(self) -> None:
        """Broadcast the pending snapshots, then end every subscriber's stream."""
        self.presence_schedule.close()
        self._detach_all()
        super().close()

    @override
    async def aclose(self) -> None:
        """Announce the pending snapshots off the loop's thread, then end streams."""
        await self.presence_schedule.aclose(self.aannounce_presence)
        self._detach_all()
        await self.hubs.aclose()

    def _detach_all(self) -> None:
        """Close and forget every subscriber, so none outlives the broker."""
        with self._lock:
            held = {
                s for subscribers in self._subscribers.values() for s in subscribers
            }
            self._subscribers.clear()
        for subscriber in held:
            subscriber.close(_CLOSED)

    @override
    def subscribe(
        self, topics: Sequence[str], *, timeout: float
    ) -> AbstractContextManager[Iterator[Message | None]]:
        """Return a context manager for a blocking subscription iterator."""
        selected = validate_topics(topics, at_least_one=True)
        subscriber = _SyncSubscriber(self.queue_size)

        @contextmanager
        def subscription() -> Generator[Iterator[Message | None]]:
            self.register(selected, subscriber)
            try:
                yield self._sync_messages(subscriber, timeout)
            finally:
                self.unregister(selected, subscriber)

        return subscription()

    def _sync_messages(
        self, subscriber: _SyncSubscriber, timeout: float
    ) -> Iterator[Message | None]:
        while True:
            with subscriber.condition:
                if not subscriber.queue and subscriber.closed is None:
                    subscriber.condition.wait(timeout)
                message = subscriber.queue.popleft() if subscriber.queue else None
                closed = subscriber.closed
            if message is None and closed is not None:
                raise BrokerConnectionError(closed)
            yield message

    @override
    def open_feed(self, probe: float) -> BrokerFeed:
        """Open the running loop's feed, one subscriber the broker queues for."""
        return _MemoryFeed(self, probe)

    def register(self, topics: Iterable[str], subscriber: _Subscriber) -> None:
        """Queue every later message of `topics` for `subscriber`."""
        with self._lock:
            for topic in topics:
                self._subscribers[topic].add(subscriber)

    def unregister(self, topics: Iterable[str], subscriber: _Subscriber) -> None:
        """Stop queueing the messages of `topics` for `subscriber`."""
        with self._lock:
            for topic in topics:
                subscribers = self._subscribers.get(topic)
                if subscribers is None:
                    continue
                subscribers.discard(subscriber)
                if not subscribers:
                    self._subscribers.pop(topic, None)

    def detach(self, subscriber: _Subscriber) -> None:
        """Stop queueing any message for `subscriber`."""
        with self._lock:
            for topic, subscribers in tuple(self._subscribers.items()):
                subscribers.discard(subscriber)
                if not subscribers:
                    self._subscribers.pop(topic, None)

    @override
    def positions(self, topics: Sequence[str]) -> dict[str, Position]:
        """Return the local topic positions, empty for topics never published."""
        selected = validate_topics(topics)
        with self._lock:
            now = self.clock()
            return {topic: self._position(topic, now) for topic in selected}

    @override
    async def apositions(self, topics: Sequence[str]) -> dict[str, Position]:
        """Return the local topic positions without leaving the event loop."""
        return self.positions(topics)


__all__ = [
    "BROKER_OPTIONS",
    "BrokerBackend",
    "MemoryBroker",
    "queue_size_errors",
    "valid_broker_options",
    "valid_queue_size",
]
