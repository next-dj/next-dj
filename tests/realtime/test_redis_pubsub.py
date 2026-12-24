import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager

import pytest
import redis

from next.realtime import BrokerConnectionError, Message
from next.realtime.hub import BrokerFeed
from next.testing import ManualClock
from tests.support.cases.realtime import LOOSE_VALUES
from tests.support.logs import count_logged, logged
from tests.support.pubsub import (
    SILENCE,
    PubSubScript,
    ScriptedRedisBroker,
    acknowledged,
    delivered,
    published_frame,
)
from tests.support.realtime import event_body
from tests.support.waits import WAIT, until_loop


type Read = Callable[[], Awaitable[Message | None]]
type _Reads = asyncio.Queue[Sequence[Message]]

PONG = {"type": "pong", "data": "x"}
TRANSPORT_FAILURES = [
    pytest.param(redis.ConnectionError("Connection closed by server."), id="closed"),
    pytest.param(redis.TimeoutError("Timeout reading from socket"), id="timeout"),
]


@pytest.fixture(params=["sync", "async"])
def mode(request: pytest.FixtureRequest) -> str:
    return request.param


@asynccontextmanager
async def _reading(
    broker: ScriptedRedisBroker,
    mode: str,
    topics: Sequence[str] = ("a",),
    wait: float = 10,
) -> AsyncGenerator[Read]:
    """Open a subscription in one mode, a blocking read run inline as it never waits."""
    if mode == "async":
        async with broker.asubscribe(topics, timeout=wait) as stream:
            yield lambda: anext(stream)
        return
    with broker.subscribe(topics, timeout=wait) as messages:

        async def read() -> Message | None:
            return next(messages)

        yield read


async def test_a_message_between_the_acknowledgements_is_read_first(
    clock: ManualClock, mode: str
) -> None:
    script = PubSubScript(clock, acknowledges=False)
    broker = ScriptedRedisBroker(script)
    early, first = published_frame(broker)
    late, second = published_frame(broker)
    script.push(acknowledged("a"), early, acknowledged("b"), late)
    async with _reading(broker, mode, ("a", "b")) as read:
        assert [await read(), await read()] == [first, second]
    await broker.aclose()


async def test_a_subscribe_nobody_asked_for_ends_the_stream(
    clock: ManualClock, mode: str
) -> None:
    script = PubSubScript(clock)
    broker = ScriptedRedisBroker(script)
    event, message = published_frame(broker)
    async with _reading(broker, mode) as read:
        script.push(event, acknowledged("a"))
        assert await read() == message
        with pytest.raises(BrokerConnectionError, match="reconnected"):
            await read()
    await broker.aclose()


async def _silent(script: PubSubScript, mode: str, read: Read) -> None:
    """Stay silent for the whole probe time, which a blocking stream yields None for."""
    pings = len(script.named("ping"))
    if mode == "sync":
        assert await read() is None
    else:
        script.push(SILENCE)
    await until_loop(lambda: len(script.named("ping")) == pings + 1)


async def test_an_idle_stream_pings_until_redis_stops_answering(
    clock: ManualClock, mode: str
) -> None:
    script = PubSubScript(clock)
    broker = ScriptedRedisBroker(script)
    async with _reading(broker, mode) as read:
        await _silent(script, mode, read)
        script.push(PONG)
        await _silent(script, mode, read)
        assert clock.now() == 20
        script.push(SILENCE)
        with pytest.raises(BrokerConnectionError, match="stopped answering"):
            await read()
    assert clock.now() == 30
    await broker.aclose()


async def test_a_read_that_ends_before_the_probe_time_sends_no_ping(
    clock: ManualClock, mode: str
) -> None:
    script = PubSubScript(clock)
    broker = ScriptedRedisBroker(script)
    event, message = published_frame(broker)
    async with _reading(broker, mode) as read:
        script.push(None, event)
        assert await read() == message
    assert script.named("ping") == []
    await broker.aclose()


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param("not a frame", id="one-line"),
        pytest.param("x\n\n{}", id="seq"),
        *(
            pytest.param(f"3\ne1\n{event_body(value)}", id=name)
            for name, value in LOOSE_VALUES.items()
        ),
    ],
)
async def test_a_malformed_frame_is_skipped_and_the_next_one_read(
    clock: ManualClock, mode: str, payload: str, caplog: pytest.LogCaptureFixture
) -> None:
    script = PubSubScript(clock)
    broker = ScriptedRedisBroker(script)
    event, message = published_frame(broker)
    async with _reading(broker, mode) as read:
        script.push(delivered(payload), event)
        assert await read() == message
    skipped = count_logged(caplog, "next.realtime.redis.codec", "Skipped a malformed")
    assert skipped == 1
    await broker.aclose()


async def test_a_subscribe_redis_never_confirms_fails_and_closes_the_connection(
    clock: ManualClock, mode: str
) -> None:
    script = PubSubScript(clock, SILENCE, acknowledges=False)
    broker = ScriptedRedisBroker(script)
    with pytest.raises(BrokerConnectionError, match="did not confirm"):
        async with _reading(broker, mode):
            pytest.fail("An unconfirmed subscription cannot enter the context")
    assert clock.now() == 5
    await until_loop(lambda: len(script.named("close")) == 1)
    await broker.aclose()


@pytest.mark.parametrize("failure", TRANSPORT_FAILURES)
@pytest.mark.parametrize("command", ["subscribe", "ping"])
async def test_a_command_redis_refuses_is_a_broker_failure(
    clock: ManualClock, mode: str, command: str, failure: Exception
) -> None:
    script = PubSubScript(clock)
    script.failures[command] = failure
    broker = ScriptedRedisBroker(script)

    async def stream() -> None:
        async with _reading(broker, mode) as read:
            script.push(SILENCE)
            await read()

    with pytest.raises(BrokerConnectionError) as caught:
        await stream()
    assert caught.value.__cause__ is failure
    await until_loop(lambda: len(script.named("close")) == 1)
    await broker.aclose()


async def test_a_cancelled_subscribe_stays_cancelled_and_closes_the_connection(
    clock: ManualClock,
) -> None:
    script = PubSubScript(clock)
    script.failures["subscribe"] = asyncio.CancelledError()
    broker = ScriptedRedisBroker(script)
    with pytest.raises(asyncio.CancelledError):
        async with broker.asubscribe(["a"], timeout=10):
            pytest.fail("A cancelled subscription cannot enter the context")
    await until_loop(lambda: len(script.named("close")) == 1)
    await broker.aclose()


@pytest.mark.parametrize(
    ("failure", "exhausted"),
    [
        (redis.exceptions.MaxConnectionsError("Too many connections"), True),
        (redis.ConnectionError("Too many connections"), False),
        (redis.ConnectionError("No connection available."), False),
        (redis.TimeoutError("Timeout reading from socket"), False),
    ],
)
async def test_an_exhausted_pool_is_told_apart_from_other_failures(
    clock: ManualClock,
    mode: str,
    caplog: pytest.LogCaptureFixture,
    failure: Exception,
    *,
    exhausted: bool,
) -> None:
    script = PubSubScript(clock)
    script.failures["subscribe"] = failure
    broker = ScriptedRedisBroker(script)
    with pytest.raises(BrokerConnectionError) as caught:
        async with _reading(broker, mode):
            pytest.fail("A refused subscription cannot enter the context")
    warnings = logged(caplog, "next.realtime.redis.clients")
    assert ("SUBSCRIBE_MAX_CONNECTIONS" in str(caught.value)) is exhausted
    assert [record.levelname for record in warnings] == ["WARNING"] * exhausted
    await broker.aclose()


@pytest.mark.parametrize("failure", TRANSPORT_FAILURES)
async def test_a_transport_failure_ends_the_stream_as_a_broker_failure(
    clock: ManualClock, mode: str, failure: Exception
) -> None:
    script = PubSubScript(clock)
    broker = ScriptedRedisBroker(script)
    async with _reading(broker, mode) as read:
        script.push(failure)
        with pytest.raises(BrokerConnectionError) as caught:
            await read()
    assert caught.value.__cause__ is failure
    await broker.aclose()


@pytest.mark.parametrize("failure", TRANSPORT_FAILURES)
async def test_a_connection_lost_before_its_acknowledgement_refuses_the_stream(
    clock: ManualClock, mode: str, failure: Exception
) -> None:
    script = PubSubScript(clock, acknowledges=False)
    script.push(failure)
    broker = ScriptedRedisBroker(script)
    with pytest.raises(BrokerConnectionError) as caught:
        async with _reading(broker, mode):
            pytest.fail("An unconfirmed subscription cannot enter the context")
    assert caught.value.__cause__ is failure
    await until_loop(lambda: len(script.named("close")) == 1)
    await broker.aclose()


async def test_a_close_waits_for_the_subscribe_still_opening_the_connection(
    clock: ManualClock,
) -> None:
    script = PubSubScript(clock)
    opened = script.gates["subscribe"] = asyncio.Event()
    broker = ScriptedRedisBroker(script)

    async def stream() -> None:
        async with broker.asubscribe(["a"], timeout=10):
            pytest.fail("A closed broker cannot enter the context")

    streaming = asyncio.ensure_future(stream())
    await until_loop(lambda: script.named("subscribing"))
    closing = asyncio.ensure_future(broker.aclose())
    await until_loop(lambda: not broker.hubs.loops())
    assert script.named("close") == []
    opened.set()
    async with asyncio.timeout(WAIT):
        await closing
        with pytest.raises(BrokerConnectionError, match="closed"):
            await streaming
    assert [name for name, *_ in script.calls] == ["subscribing", "subscribe", "close"]


@asynccontextmanager
async def _feeding(script: PubSubScript) -> AsyncGenerator[tuple[BrokerFeed, _Reads]]:
    """Open a feed and read it in a task the way the hub does, until the block ends."""
    broker = ScriptedRedisBroker(script)
    feed = broker.open_feed(10)
    batches: _Reads = asyncio.Queue()

    async def read() -> None:
        while True:
            batches.put_nowait(await feed.receive())

    reader = asyncio.ensure_future(read())
    try:
        yield feed, batches
    finally:
        reader.cancel()
        await asyncio.wait((reader,))
        await feed.aclose()
        await broker.aclose()


async def test_an_overdue_acknowledgement_fails_a_listen_while_the_read_is_open(
    clock: ManualClock,
) -> None:
    script = PubSubScript(clock, acknowledges=False)
    async with _feeding(script) as (feed, _):
        listening = asyncio.ensure_future(feed.listen(("a",)))
        await until_loop(lambda: clock.armed == (5,))
        clock.advance(5)
        with pytest.raises(BrokerConnectionError, match="did not confirm"):
            await listening


async def test_an_acknowledgement_at_the_deadline_confirms_a_listen(
    clock: ManualClock,
) -> None:
    script = PubSubScript(clock, acknowledges=False)
    async with _feeding(script) as (feed, _):
        listening = asyncio.ensure_future(feed.listen(("a",)))
        await until_loop(lambda: clock.armed == (5,))
        script.push(acknowledged("a"))
        clock.advance(5)
        async with asyncio.timeout(WAIT):
            assert await listening is None


async def test_listens_of_one_topic_are_confirmed_in_order(clock: ManualClock) -> None:
    script = PubSubScript(clock, acknowledges=False)
    async with _feeding(script) as (feed, _):
        first, second = (asyncio.ensure_future(feed.listen(("a",))) for _ in range(2))
        await until_loop(lambda: len(script.named("subscribe")) == 2)
        script.push(acknowledged("a"))
        async with asyncio.timeout(WAIT):
            await first
        assert not second.done()
        script.push(acknowledged("a"))
        async with asyncio.timeout(WAIT):
            await second


async def test_a_listen_that_gave_up_leaves_its_acknowledgement_expected(
    clock: ManualClock,
) -> None:
    script = PubSubScript(clock, acknowledges=False)
    async with _feeding(script) as (feed, batches):
        listening = asyncio.ensure_future(feed.listen(("a",)))
        await until_loop(lambda: clock.armed == (5,))
        listening.cancel()
        with pytest.raises(asyncio.CancelledError):
            await listening
        script.push(acknowledged("a"), SILENCE)
        async with asyncio.timeout(WAIT):
            assert await batches.get() == ()
    assert len(script.named("ping")) == 1


async def test_a_closed_feed_fails_its_listens_and_sends_nothing_more(
    clock: ManualClock,
) -> None:
    script = PubSubScript(clock, acknowledges=False)
    feed = ScriptedRedisBroker(script).open_feed(10)
    given_up, listening = (
        asyncio.ensure_future(feed.listen((topic,))) for topic in ("z", "a")
    )
    await until_loop(lambda: len(script.named("subscribe")) == 2)
    given_up.cancel()
    with pytest.raises(asyncio.CancelledError):
        await given_up
    await feed.aclose()
    with pytest.raises(BrokerConnectionError, match="closed"):
        await listening
    with pytest.raises(BrokerConnectionError, match="closed"):
        await feed.listen(("b",))
    await feed.unlisten(("a",))
    assert [name for name, *_ in script.calls] == [
        *("subscribing", "subscribe") * 2,
        "close",
    ]
