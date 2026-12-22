import asyncio
import threading
import time
from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from queue import SimpleQueue

import pytest
from django.core.exceptions import ImproperlyConfigured

from next.realtime import (
    BrokerConnectionError,
    InvalidTopicError,
    MemoryBroker,
    Position,
)
from next.realtime.backends import _Ingress, _Queued, _SyncSubscriber
from next.realtime.signals import message_dropped
from next.testing import capture_signals
from tests.support.realtime import (
    PlainBroker,
    ServerClock,
    anext_item,
    refresh_envelope,
)
from tests.support.waits import WAIT, until, until_loop


def test_memory_publish_per_topic_numbers_sequences_and_epochs() -> None:
    backend = MemoryBroker()
    first = backend.publish("poll:1", refresh_envelope())
    second = backend.publish("poll:2", refresh_envelope())
    third = backend.publish("poll:1", refresh_envelope())

    assert (first.seq, second.seq, third.seq) == (1, 1, 2)
    assert first.epoch == third.epoch != second.epoch
    assert backend.positions(["poll:1", "poll:2", "poll:empty", "poll:1"]) == {
        "poll:1": Position(first.epoch, 2),
        "poll:2": Position(second.epoch, 1),
        "poll:empty": Position("", 0),
    }
    with backend.subscribe(["poll:1"], timeout=0.01) as messages:
        assert next(messages) is None
        backend.publish("poll:1", refresh_envelope())
        assert next(messages).seq == 3


def test_memory_sync_subscriber_overflow_keeps_newest_messages() -> None:
    backend = MemoryBroker({"OPTIONS": {"QUEUE_SIZE": 2}})
    with backend.subscribe(["poll:1"], timeout=0.01) as messages:
        for _ in range(3):
            backend.publish("poll:1", refresh_envelope())
        assert [next(messages).seq for _ in range(2)] == [2, 3]


@contextmanager
def _once_read_waits(clock: ServerClock, act: Callable[[], object]) -> Generator[None]:
    def run() -> None:
        until(lambda: bool(clock.armed))
        act()

    actor = threading.Thread(target=run, daemon=True)
    actor.start()
    try:
        yield
    finally:
        actor.join(WAIT)


def test_memory_publication_wakes_a_waiting_sync_subscriber(clock: ServerClock) -> None:
    backend = MemoryBroker()
    with (
        backend.subscribe(["poll:1"], timeout=15) as messages,
        _once_read_waits(clock, lambda: backend.publish("poll:1", refresh_envelope())),
    ):
        assert next(messages).seq == 1


def test_memory_close_wakes_a_waiting_sync_subscriber(clock: ServerClock) -> None:
    backend = MemoryBroker()
    with (
        backend.subscribe(["poll:1"], timeout=15) as messages,
        _once_read_waits(clock, backend.close),
        pytest.raises(BrokerConnectionError, match="memory broker closed"),
    ):
        next(messages)


def test_memory_fanout_thirty_bounded_subscribers_keep_newest() -> None:
    backend = MemoryBroker({"OPTIONS": {"QUEUE_SIZE": 1}})
    with ExitStack() as stack:
        subscribers = [
            stack.enter_context(backend.subscribe(["poll:1"], timeout=0.01))
            for _ in range(30)
        ]
        backend.publish("poll:1", refresh_envelope())
        backend.publish("poll:1", refresh_envelope())
        assert [next(messages).seq for messages in subscribers] == [2] * 30


def test_memory_subscribe_duplicate_topics_delivers_once_and_unregisters() -> None:
    backend = MemoryBroker()
    with backend.subscribe(["poll:1", "poll:1"], timeout=0.01) as messages:
        backend.publish("poll:1", refresh_envelope())
        assert next(messages).seq == 1
    assert backend._subscribers == {}


def test_memory_subscribe_invalid_topics_raise() -> None:
    backend = MemoryBroker()
    with pytest.raises(ValueError, match="at least one topic"):
        backend.subscribe([], timeout=0.01)
    with pytest.raises(InvalidTopicError):
        backend.subscribe(["next:reserved"], timeout=0.01)


def test_memory_publish_invalid_input_raises() -> None:
    backend = MemoryBroker()
    with pytest.raises(InvalidTopicError):
        backend.publish("bad topic", refresh_envelope())
    with pytest.raises(TypeError, match="Envelope"):
        backend.publish("poll:1", object())


@pytest.mark.parametrize("size", [0, -1, True, "2"])
def test_memory_queue_size_not_positive_integer_raises(size: object) -> None:
    with pytest.raises(ImproperlyConfigured, match="QUEUE_SIZE"):
        MemoryBroker({"OPTIONS": {"QUEUE_SIZE": size}})


@pytest.mark.parametrize("options", ["invalid", 3, ["QUEUE_SIZE"]])
def test_broker_options_of_no_mapping_raise(options: object) -> None:
    with pytest.raises(ImproperlyConfigured, match=r"\['OPTIONS'\] must be a mapping"):
        MemoryBroker({"OPTIONS": options})


def test_broker_options_of_none_read_as_empty() -> None:
    assert MemoryBroker({"OPTIONS": None}).options == {}


async def test_memory_async_subscriber_thread_publish_is_delivered_in_order() -> None:
    backend = MemoryBroker()
    async with backend.asubscribe(["poll:1"], timeout=0.1) as messages:
        publisher = threading.Thread(
            target=backend.publish, args=("poll:1", refresh_envelope())
        )
        publisher.start()
        async with asyncio.timeout(5):
            message = await anext_item(messages)
        publisher.join(timeout=1)
        assert message.seq == 1
        assert await backend.apositions(["poll:1"]) == {
            "poll:1": Position(message.epoch, 1)
        }
    await until_loop(lambda: backend._subscribers == {})


async def test_memory_async_subscriber_idle_yields_none(clock: ServerClock) -> None:
    backend = MemoryBroker()
    async with backend.asubscribe(["poll:1"], timeout=15) as messages:
        reading = asyncio.ensure_future(anext(messages))
        await until_loop(lambda: clock.armed == (15,))
        clock.advance(15)
        assert await reading is None


async def test_ingress_repeated_enqueue_coalesces_wakeups() -> None:
    ingress = _Ingress(asyncio.get_running_loop(), 4)
    message = MemoryBroker().publish("poll:1", refresh_envelope())
    assert ingress.enqueue(message) is _Queued.KEPT
    assert ingress.enqueue(message) is _Queued.KEPT
    assert await ingress.drain() == (message, message)
    ingress.ready.set()
    reading = asyncio.ensure_future(ingress.drain())
    await asyncio.sleep(0)
    assert not reading.done()
    ingress.enqueue(message)
    assert await reading == (message,)


def test_ingress_of_a_closed_loop_is_dropped_on_publish() -> None:
    loop = asyncio.new_event_loop()
    ingress = _Ingress(loop, 1)
    loop.close()
    backend = MemoryBroker()
    backend.register(["poll:1", "poll:2"], ingress)
    kept = _SyncSubscriber(1)
    backend.register(["poll:1"], kept)
    backend.publish("poll:1", refresh_envelope())
    assert backend._subscribers == {"poll:1": {kept}}


async def test_ingress_that_falls_a_queue_behind_fails_its_feed() -> None:
    ingress = _Ingress(asyncio.get_running_loop(), 1)
    message = MemoryBroker().publish("poll:1", refresh_envelope())
    ingress.enqueue(message)
    ingress.enqueue(message)
    ingress.enqueue(message)
    assert await ingress.drain() == (message,)
    with pytest.raises(BrokerConnectionError, match="fell a whole queue"):
        await ingress.drain()


async def test_ingress_closed_while_idle_wakes_its_reader() -> None:
    ingress = _Ingress(asyncio.get_running_loop(), 1)
    reading = asyncio.ensure_future(ingress.drain())
    await asyncio.sleep(0)
    ingress.close("gone")
    ingress.close("again")
    with pytest.raises(BrokerConnectionError, match="gone"):
        await reading


class _JustRead(SimpleQueue):
    """A queue the reader takes one message from right after the publisher sized it."""

    def qsize(self) -> int:
        """Return the size from before the read."""
        return super().qsize() + 1


def test_a_message_the_reader_took_first_is_not_reported_as_dropped() -> None:
    subscriber = _SyncSubscriber(1)
    subscriber.queue = _JustRead()
    message = MemoryBroker().publish("poll:1", refresh_envelope())
    assert subscriber.enqueue(message) is _Queued.KEPT
    assert subscriber.take(WAIT) == message


def test_a_drop_that_races_a_read_is_reported() -> None:
    subscriber = _SyncSubscriber(2)
    subscriber.queue = _JustRead()
    broker = MemoryBroker()
    first, second = (broker.publish("poll:1", refresh_envelope()) for _ in range(2))
    subscriber.queue.put(first)
    assert subscriber.enqueue(second) is _Queued.DROPPED
    assert subscriber.take(WAIT) == second


def test_memory_unregister_unknown_topic_is_noop() -> None:
    backend = MemoryBroker()
    subscriber = _SyncSubscriber(1)
    backend.unregister(["poll:missing"], subscriber)
    assert backend._subscribers == {}


def test_memory_unregister_shared_topic_keeps_other_subscribers() -> None:
    backend = MemoryBroker()
    first = _SyncSubscriber(1)
    second = _SyncSubscriber(1)
    backend.register(["poll:1"], first)
    backend.register(["poll:1"], second)
    backend.unregister(["poll:1"], first)
    assert backend._subscribers["poll:1"] == {second}


def test_memory_sync_overflow_sends_message_dropped() -> None:
    backend = MemoryBroker({"OPTIONS": {"QUEUE_SIZE": 1}})
    with (
        capture_signals(message_dropped) as recorder,
        backend.subscribe(["poll:1"], timeout=0.01),
    ):
        backend.publish("poll:1", refresh_envelope())
        second = backend.publish("poll:1", refresh_envelope())
        backend.broadcast("poll:1", refresh_envelope())
    events = recorder.events_for(message_dropped)
    first = events[0]
    assert (first.kwargs["message"], first.kwargs["count"]) == (second, 1)
    assert len(events) == 2
    assert events[0].sender is MemoryBroker


def test_memory_close_ends_sync_streams_with_a_broker_error() -> None:
    backend = MemoryBroker()
    with backend.subscribe(["poll:1"], timeout=5) as messages:
        published = backend.publish("poll:1", refresh_envelope())
        backend.close()
        assert next(messages) == published
        with pytest.raises(BrokerConnectionError, match="memory broker closed"):
            next(messages)
    assert backend._subscribers == {}


async def test_memory_aclose_ends_async_streams_with_a_broker_error() -> None:
    backend = MemoryBroker()
    async with backend.asubscribe(["poll:1"], timeout=5) as messages:
        await backend.aclose()
        with pytest.raises(BrokerConnectionError):
            await anext(messages)
    assert backend._subscribers == {}


def test_memory_gap_numbers_past_the_lost_publishes() -> None:
    backend = MemoryBroker({}, replay={"SIZE": 10, "TTL": 60})
    first = backend.publish("poll:1", refresh_envelope(), gap=3)
    second = backend.publish("poll:1", refresh_envelope(), gap=2)
    assert (first.seq, second.seq) == (1, 4)
    assert not backend.replay("poll:1", Position(first.epoch, 0)).complete


async def test_memory_asubscribe_empty_topics_raises() -> None:
    backend = MemoryBroker()
    with pytest.raises(ValueError, match="at least one topic"):
        backend.asubscribe([], timeout=0.01)


def test_memory_rebuilt_counter_starts_new_epoch() -> None:
    first = MemoryBroker().publish("poll:1", refresh_envelope())
    second = MemoryBroker().publish("poll:1", refresh_envelope())
    assert first.seq == second.seq == 1
    assert first.epoch
    assert first.epoch != second.epoch


def test_memory_positions_invalid_topic_raises() -> None:
    with pytest.raises(InvalidTopicError):
        MemoryBroker().positions(["next:reserved"])


def test_validate_publication_bad_topic_or_envelope_raises() -> None:
    backend = MemoryBroker()
    envelope = refresh_envelope()
    assert backend.validate_publication("poll:1", envelope) is envelope
    with pytest.raises(InvalidTopicError):
        backend.validate_publication("bad topic", envelope)
    with pytest.raises(TypeError, match="Envelope"):
        backend.validate_publication("poll:1", object())


async def test_backend_default_close_hooks_keep_broker_usable() -> None:
    backend = MemoryBroker()
    backend.close()
    await backend.aclose()
    with backend.subscribe(["poll:1"], timeout=0.01) as messages:
        published = backend.publish("poll:1", refresh_envelope())
        assert next(messages) == published


def test_memory_broker_stamps_the_wall_clock_whatever_clock_it_times_on(
    clock: ServerClock,
) -> None:
    broker = MemoryBroker(replay={"SIZE": 10, "TTL": 5})
    before = time.time()
    first = broker.publish("poll:1", refresh_envelope())
    clock.advance(4.9)
    second = broker.broadcast("poll:1", refresh_envelope())
    assert before <= first.published_at <= second.published_at <= time.time()
    assert broker.replay("poll:1", Position(first.epoch, 0)).messages == (first,)
    clock.advance(0.1)
    assert broker.positions(["poll:1"])["poll:1"] == Position("", 0)
    broker.close()


class _ClosingBroker(PlainBroker):
    def __init__(self) -> None:
        super().__init__()
        self.closed_on_a_loop: list[bool] = []

    def close(self) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            self.closed_on_a_loop.append(False)
        else:
            self.closed_on_a_loop.append(True)


async def test_backend_default_aclose_runs_close_off_the_event_loop() -> None:
    backend = _ClosingBroker()
    await backend.aclose()
    assert backend.closed_on_a_loop == [False]


def test_a_broker_without_a_feed_names_the_override_it_needs() -> None:
    with pytest.raises(NotImplementedError, match="PlainBroker opens no feed"):
        PlainBroker().open_feed(1)


async def test_memory_async_streams_unlisten_a_topic_one_of_them_left() -> None:
    backend = MemoryBroker()
    async with backend.asubscribe(["poll:1"], timeout=1):
        async with backend.asubscribe(["poll:2"], timeout=1):
            assert set(backend._subscribers) == {"poll:1", "poll:2"}
        await until_loop(lambda: set(backend._subscribers) == {"poll:1"})
    await until_loop(lambda: backend._subscribers == {})
