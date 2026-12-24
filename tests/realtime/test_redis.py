import asyncio
import json
import math
import sys
import threading
from collections.abc import Callable
from contextlib import AsyncExitStack, ExitStack
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import pytest
import redis
import redis.asyncio
from django.core.exceptions import ImproperlyConfigured
from redis.crc import key_slot

from next.caches import FORK
from next.conf.shapes import Shape, text
from next.partial import Patches
from next.realtime import BrokerConnectionError, Position, Presence, RedisBroker
from next.realtime.hub import BrokerFeed
from next.realtime.redis.codec import decode_message
from tests.support.cases.realtime import (
    INVALID_CONNECTION_LIMITS,
    INVALID_REDIS_URLS,
    LOOSE_VALUES,
)
from tests.support.logs import count_logged, logged
from tests.support.realtime import (
    FakeServerBroker,
    ServerClock,
    event_body,
    message_payload,
    refresh_envelope,
    silent_schedule,
)
from tests.support.waits import WAIT, until_loop


def _broker(**options: object) -> FakeServerBroker:
    return FakeServerBroker(fakeredis.FakeServer(), config={"OPTIONS": options})


@pytest.fixture()
def broker() -> FakeServerBroker:
    return _broker()


def test_two_publishes_share_an_epoch_under_prefixed_keys() -> None:
    broker = _broker(PREFIX="app:realtime:")
    envelope = Patches(None, echo_of="r1").refresh(zone="results").envelope()

    first = broker.publish("poll:1", envelope)
    second = broker.publish("poll:1", envelope)

    assert (first.seq, second.seq) == (1, 2)
    assert first.epoch == second.epoch
    assert len(first.epoch) == 16
    assert broker.positions(["poll:1", "poll:empty"]) == {
        "poll:1": Position(first.epoch, 2),
        "poll:empty": Position("", 0),
    }
    assert broker.store.hgetall("app:realtime:seq:{poll:1}") == {
        "seq": "2",
        "epoch": first.epoch,
    }
    published = [command for command in broker.commands if command[0] == "EVALSHA"]
    assert all("app:realtime:topic:poll:1" in command for command in published)


def test_a_lost_counter_or_epoch_starts_a_new_epoch(broker: FakeServerBroker) -> None:
    first = broker.publish("poll:1", refresh_envelope())
    broker.store.delete("next:seq:{poll:1}")
    restarted = broker.publish("poll:1", refresh_envelope())
    broker.store.hdel("next:seq:{poll:1}", "epoch")
    regenerated = broker.publish("poll:1", refresh_envelope())
    following = broker.publish("poll:1", refresh_envelope())

    assert restarted.seq == 1
    assert restarted.epoch != first.epoch
    assert regenerated.seq == 2
    assert regenerated.epoch not in {first.epoch, restarted.epoch}
    assert following.epoch == regenerated.epoch


def test_a_publish_runs_one_script_on_the_counter_and_the_log(
    broker: FakeServerBroker,
) -> None:
    broker.publish("poll:1", refresh_envelope())
    broker.commands.clear()
    broker.publish("poll:1", refresh_envelope())

    ((name, _, numkeys, *keys_and_args),) = broker.commands
    assert (name, numkeys) == ("EVALSHA", 2)
    assert keys_and_args[:3] == [
        "next:seq:{poll:1}",
        "next:log:{poll:1}",
        "next:topic:poll:1",
    ]
    assert keys_and_args[-3:] == ["100", "300000", "0"]


async def test_the_client_options_reach_every_pool() -> None:
    client = {"db": 0, "socket_keepalive": False, "health_check_interval": 7}
    broker = _broker(
        URL="redis://cache/0",
        CLIENT=client,
        HEALTH_CHECK_INTERVAL=3,
        SUBSCRIBE_MAX_CONNECTIONS=9,
    )
    await broker.apositions(["poll:1"])
    commands = {**client, "decode_responses": True}
    streams = {**commands, "max_connections": 9}
    assert broker.requested == [
        ("redis://cache/0", commands, False),
        ("redis://cache/0", streams, False),
        ("redis://cache/0", commands, True),
        ("redis://cache/0", streams, True),
    ]
    await broker.aclose()


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({}, {"health_check_interval": 10.0}),
        ({"HEALTH_CHECK_INTERVAL": 3}, {"health_check_interval": 3}),
        (
            {"CLIENT": {"max_connections": 50}},
            {"health_check_interval": 10.0, "max_connections": 50},
        ),
    ],
    ids=["defaults", "interval", "shared-limit"],
)
def test_the_stream_pool_starts_from_the_options_of_the_command_pool(
    options: dict[str, object], expected: dict[str, object]
) -> None:
    broker = _broker(**options)
    kept = {"decode_responses": True, "socket_keepalive": True, **expected}
    assert [requested for _, requested, _ in broker.requested] == [kept, kept]


def test_the_default_clients_come_from_the_url(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, str, object]] = []

    def factory(kind: str) -> Callable[..., fakeredis.FakeRedis]:
        def from_url(url: str, **options: object) -> fakeredis.FakeRedis:
            asked.append((kind, url, options["health_check_interval"]))
            return fakeredis.FakeRedis()

        return from_url

    monkeypatch.setattr(redis.Redis, "from_url", factory("sync"))
    monkeypatch.setattr(redis.asyncio.Redis, "from_url", factory("async"))
    broker = RedisBroker({"OPTIONS": {"URL": "redis://cache/1"}})
    options = {"health_check_interval": 1}
    broker.create_client("redis://cache/2", options, asynchronous=True)
    broker.close()
    assert asked == [
        ("sync", "redis://cache/1", 10.0),
        ("sync", "redis://cache/1", 10.0),
        ("async", "redis://cache/2", 1),
    ]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        *(("URL", value) for value in INVALID_REDIS_URLS),
        *(("PREFIX", value) for value in ("", ":::", "{tenant}", "app}", 7)),
        *(
            ("HEALTH_CHECK_INTERVAL", value)
            for value in (-1, True, "5", None, math.inf, math.nan)
        ),
        *(
            ("CLIENT", value)
            for value in (["max_connections"], {1: 2}, {"decode_responses": False})
        ),
        *(("SUBSCRIBE_MAX_CONNECTIONS", value) for value in INVALID_CONNECTION_LIMITS),
        *(("QUEUE_SIZE", value) for value in (0, True, "2")),
    ],
)
def test_the_broker_refuses_what_its_check_reports(
    monkeypatch: pytest.MonkeyPatch, name: str, value: object
) -> None:
    built = MagicMock(spec=RedisBroker.create_client)
    monkeypatch.setattr(RedisBroker, "create_client", built)
    options = {name: value}
    [error] = RedisBroker.check_options(options)
    with pytest.raises(ImproperlyConfigured, match=name) as caught:
        RedisBroker({"OPTIONS": options})
    assert str(caught.value) == error.msg
    built.assert_not_called()


@pytest.mark.parametrize(
    "options",
    [
        {"URL": "redis://user:hunter2/x@cache:6379/0"},
        {"URL": "user:hunter2@cache:6379"},
        {"CLIENT": "redis://:hunter2@cache"},
        "redis://:hunter2@cache",
    ],
    ids=["port", "scheme", "client", "options"],
)
def test_a_refused_credential_is_never_quoted(options: object) -> None:
    with pytest.raises(ImproperlyConfigured) as caught:
        RedisBroker({"OPTIONS": options})
    assert "hunter2" not in str(caught.value)


class _WideBroker(FakeServerBroker):
    option_section = RedisBroker.option_section | {
        "URL": Shape(text, "a Sentinel URL", secret=True),
        "PREFIX": Shape(text, "a string"),
    }


def test_a_subclass_widens_the_url_and_the_prefix_it_takes() -> None:
    options = {"URL": "redis+sentinel://user:hunter2@cache", "PREFIX": "{app}"}
    assert _WideBroker.check_options(options) == []
    broker = _WideBroker(fakeredis.FakeServer(), config={"OPTIONS": options})
    assert [url for url, *_ in broker.requested] == [options["URL"]] * 2
    assert broker.topic_key("seq", "a") == "{app}:seq:{a}"


async def test_streams_of_one_loop_share_one_stream_connection() -> None:
    broker = _broker(SUBSCRIBE_MAX_CONNECTIONS=1)
    async with (
        broker.asubscribe(["poll:1"], timeout=WAIT) as first,
        broker.asubscribe(["poll:1", "poll:2"], timeout=WAIT) as second,
    ):
        message = await broker.apublish("poll:1", refresh_envelope())
        received = await anext(first)
        assert received == message
        assert await anext(second) is received
    await broker.aclose()


def test_a_publish_fans_out_to_every_blocking_stream(broker: FakeServerBroker) -> None:
    with ExitStack() as stack:
        streams = [
            stack.enter_context(broker.subscribe(["poll:1"], timeout=WAIT))
            for _ in range(30)
        ]
        published = broker.publish("poll:1", refresh_envelope())
        assert [next(messages) for messages in streams] == [published] * 30


def test_a_publish_preserves_json_types_and_precision(broker: FakeServerBroker) -> None:
    detail = {
        "empty_array": [],
        "empty_object": {},
        "nested": [{"values": [], "label": '"seq":0'}],
        "integer": 9007199254740991,
        "fraction": 0.12345678901234567,
        "label": "Тест\nline",
    }
    envelope = Patches(None).event("room:update", detail).envelope()
    with broker.subscribe(["room:json"], timeout=WAIT) as messages:
        published = broker.publish("room:json", envelope)
        received = next(messages)
    assert published.envelope == envelope
    assert received == published


def test_a_blocking_stream_whose_connection_reopened_is_lost(
    broker: FakeServerBroker,
) -> None:
    with broker.subscribe(["poll:1"], timeout=WAIT) as messages:
        broker.clients[1].connection_pool.disconnect()
        with pytest.raises(BrokerConnectionError, match="reconnected"):
            next(messages)


async def _live_feed(broker: FakeServerBroker, probe: float) -> BrokerFeed:
    """Open a feed of one topic, read up to a message so nothing is left unread."""
    feed = broker.open_feed(probe)
    reading = asyncio.ensure_future(feed.receive())
    await feed.listen(["poll:1"])
    message = await broker.apublish("poll:1", refresh_envelope())
    assert await reading == (message,)
    return feed


async def test_a_feed_whose_connection_reopened_is_lost(
    broker: FakeServerBroker,
) -> None:
    feed = await _live_feed(broker, WAIT)
    await broker.clients[3].connection_pool.disconnect()
    with pytest.raises(BrokerConnectionError, match="reconnected"):
        await feed.receive()
    await feed.aclose()
    await broker.aclose()


def test_a_blocking_stream_outlives_every_ping_redis_answers(
    clock: ServerClock, broker: FakeServerBroker
) -> None:
    with broker.subscribe(["poll:1"], timeout=10) as messages:
        for _ in range(3):
            clock.advance(10)
            assert next(messages) is None


async def test_a_feed_outlives_every_ping_redis_answers(
    clock: ServerClock, broker: FakeServerBroker
) -> None:
    feed = await _live_feed(broker, 10)
    for _ in range(3):
        clock.advance(10)
        assert await feed.receive() == ()
    await feed.aclose()
    await broker.aclose()


class _UnloadedBroker(FakeServerBroker):
    """A broker whose pipelines load no script, as those of a Redis Cluster."""

    def create_client(self, url, options, *, asynchronous):
        client = super().create_client(url, options, asynchronous=asynchronous)
        opened = client.pipeline

        def pipeline(**kwargs: object) -> object:
            pipe = opened(**kwargs)
            pipe.load_scripts = AsyncMock() if asynchronous else MagicMock()
            return pipe

        client.pipeline = pipeline
        return client


@pytest.mark.parametrize("mode", ["sync", "async"])
async def test_a_script_the_pipeline_never_loaded_runs_on_its_own(mode: str) -> None:
    broker = _UnloadedBroker(fakeredis.FakeServer(), schedule=silent_schedule)
    for topic in ("a", "b"):
        broker.join(topic, "tab", None, 30)
    broker.commands.clear()
    topics = ("a", "gone", "b")
    for _ in range(2):
        if mode == "sync":
            pruned = broker.touch_all(topics, "tab", 30)
        else:
            pruned = await broker.atouch_all(topics, "tab", 30)
        assert pruned == ("gone",)
    assert [command[0] for command in broker.commands].count("SCRIPT LOAD") == 1
    await broker.aclose()


@pytest.mark.parametrize("mode", ["sync", "async"])
async def test_a_command_that_fails_in_a_pipeline_raises_its_error(
    broker: FakeServerBroker, mode: str
) -> None:
    broker.store.set("next:seq:{a}", "no hash")

    async def positions() -> object:
        if mode == "sync":
            return broker.positions(["b", "a"])
        return await broker.apositions(["b", "a"])

    with pytest.raises(redis.ResponseError, match="WRONGTYPE"):
        await positions()
    await broker.aclose()


async def test_an_async_stream_reads_what_the_loop_published(
    broker: FakeServerBroker,
) -> None:
    async with broker.asubscribe(["poll:1"], timeout=WAIT) as messages:
        message = await broker.apublish("poll:1", refresh_envelope())
        assert await anext(messages) == message
    assert message.seq == 1
    assert await broker.apositions(["poll:1", "poll:2"]) == {
        "poll:1": Position(message.epoch, 1),
        "poll:2": Position("", 0),
    }
    await broker.aclose()


type _Closing = tuple[object, asyncio.AbstractEventLoop | None, threading.Thread]


def _closings(broker: FakeServerBroker) -> list[_Closing]:
    """Record the close of every client built so far with its loop and thread."""
    closed: list[_Closing] = []

    def watch(client: object, *, asynchronous: bool) -> None:
        close = client.aclose if asynchronous else client.close

        def sync_close() -> None:
            closed.append((client, None, threading.current_thread()))
            close()

        async def async_close() -> None:
            running = asyncio.get_running_loop()
            closed.append((client, running, threading.current_thread()))
            await close()

        if asynchronous:
            client.aclose = async_close
        else:
            client.close = sync_close

    for client, (_, _, asynchronous) in zip(
        broker.clients, broker.requested, strict=True
    ):
        watch(client, asynchronous=asynchronous)
    return closed


def test_every_loop_has_clients_of_its_own_and_closes_them_as_it_ends(
    broker: FakeServerBroker,
) -> None:
    async def publish_twice() -> tuple[asyncio.AbstractEventLoop, list[_Closing]]:
        await broker.apublish("poll:1", refresh_envelope())
        closed = _closings(broker)
        await broker.apublish("poll:1", refresh_envelope())
        return asyncio.get_running_loop(), closed

    for built in (4, 6):
        loop, closed = asyncio.run(publish_twice())
        assert len(broker.clients) == built
        assert [client for client, *_ in closed] == broker.clients[-2:]
        assert {running for _, running, _ in closed} == {loop}
    assert broker.positions(["poll:1"])["poll:1"].seq == 4


async def test_an_aclose_releases_every_client_and_the_sync_ones_off_the_loop(
    broker: FakeServerBroker,
) -> None:
    await broker.apositions(["poll:1"])
    closed = _closings(broker)
    await broker.aclose()
    commands, streams, loop_commands, loop_streams = broker.clients
    assert [client for client, *_ in closed] == [
        loop_commands,
        loop_streams,
        commands,
        streams,
    ]
    running = asyncio.get_running_loop()
    assert [loop for _, loop, _ in closed] == [running, running, None, None]
    assert threading.main_thread() not in {thread for *_, thread in closed[2:]}


async def test_an_aclose_without_a_loop_client_closes_the_sync_ones(
    broker: FakeServerBroker,
) -> None:
    closed = _closings(broker)
    await broker.aclose()
    assert [client for client, *_ in closed] == broker.clients
    assert len(broker.clients) == 2


def test_a_close_waits_for_the_clients_of_a_loop_in_another_thread(
    broker: FakeServerBroker,
) -> None:
    loop = asyncio.new_event_loop()
    worker = threading.Thread(target=loop.run_forever)
    worker.start()
    using = broker.apositions(["poll:1"])
    asyncio.run_coroutine_threadsafe(using, loop).result(WAIT)
    closed = _closings(broker)
    broker.close()
    assert [running for _, running, _ in closed] == [loop, loop, None, None]
    loop.call_soon_threadsafe(loop.stop)
    worker.join(WAIT)
    loop.run_until_complete(loop.shutdown_asyncgens())
    loop.close()
    assert len(closed) == 4


def _refuse_to_close() -> None:
    msg = "closed"
    raise OSError(msg)


async def test_a_failed_close_of_the_commands_still_closes_the_streams(
    broker: FakeServerBroker, caplog: pytest.LogCaptureFixture
) -> None:
    async def refuse() -> None:
        _refuse_to_close()

    await broker.apositions(["poll:1"])
    closed = _closings(broker)
    commands, streams, loop_commands, loop_streams = broker.clients
    commands.close = _refuse_to_close
    loop_commands.aclose, closing = refuse, loop_commands.aclose
    with pytest.raises(OSError, match="closed"):
        await broker.aclose()
    assert [client for client, *_ in closed] == [loop_streams, streams]
    assert count_logged(caplog, "next.realtime.hub", "Could not close a realtime") == 1
    await closing()


def test_a_forked_child_builds_loop_clients_of_its_own(
    broker: FakeServerBroker,
) -> None:
    loop = asyncio.new_event_loop()
    loop.run_until_complete(broker.apositions(["poll:1"]))
    loop.run_until_complete(broker.apositions(["poll:1"]))
    assert len(broker.clients) == 4
    FORK.move()
    loop.run_until_complete(broker.apositions(["poll:1"]))
    assert len(broker.clients) == 6
    loop.run_until_complete(loop.shutdown_asyncgens())
    loop.close()


async def test_a_subscribe_to_no_topic_is_refused(broker: FakeServerBroker) -> None:
    with pytest.raises(ValueError, match="at least one topic"):
        broker.subscribe([], timeout=WAIT)
    with pytest.raises(ValueError, match="at least one topic"):
        broker.asubscribe([], timeout=WAIT)


def test_a_missing_redis_package_names_the_optional_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "redis", None)
    monkeypatch.setitem(sys.modules, "redis.asyncio", None)
    with pytest.raises(ImproperlyConfigured, match=r"next\.dj\[broker\]"):
        RedisBroker()


_BODY = json.dumps(message_payload())


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param("not a frame", id="one-line"),
        pytest.param(None, id="none"),
        pytest.param(f"3\ne1\n{_BODY}".encode(), id="bytes"),
        pytest.param("3\ne1\nnot json", id="body"),
        pytest.param("3\ne1\n[]", id="body-list"),
        pytest.param(f"x\ne1\n{_BODY}", id="seq"),
        pytest.param("presence\n{}\n1", id="empty-head"),
        pytest.param(
            'presence\n{"topic":"a","version":1,"published_at":1}\n1', id="head-version"
        ),
        pytest.param(
            'presence\n{"topic":"a","version":"v","published_at":1}\nx', id="count"
        ),
        pytest.param(
            'presence\n{"topic":"a","version":"v","published_at":NaN}\n1', id="head-nan"
        ),
        *(
            pytest.param(f"3\ne1\n{event_body(value)}", id=f"body-{name}")
            for name, value in LOOSE_VALUES.items()
        ),
        pytest.param(f"3\ne1\n{event_body('[' * 100_000)}", id="body-too-deep"),
    ],
)
def test_a_frame_no_broker_wrote_is_skipped_and_logged(
    payload: object, caplog: pytest.LogCaptureFixture
) -> None:
    assert decode_message(payload) is None
    assert count_logged(caplog, "next.realtime.redis.codec", "Skipped a malformed") == 1


async def test_a_publish_of_no_envelope_is_refused(broker: FakeServerBroker) -> None:
    with pytest.raises(TypeError, match="Envelope"):
        broker.publish("poll:1", object())
    with pytest.raises(TypeError, match="Envelope"):
        await broker.apublish("poll:1", object())
    assert broker.commands == []
    await broker.aclose()


def _operation(broker: FakeServerBroker, name: str) -> object:
    if name.endswith("publish"):
        return getattr(broker, name)("poll:1", refresh_envelope())
    return getattr(broker, name)(["poll:1"])


@pytest.mark.parametrize("name", ["publish", "positions"])
def test_a_command_on_a_dead_server_is_a_broker_failure(
    broker: FakeServerBroker, name: str
) -> None:
    broker.server.connected = False
    with pytest.raises(BrokerConnectionError) as caught:
        _operation(broker, name)
    assert isinstance(caught.value.__cause__, redis.ConnectionError)


@pytest.mark.parametrize("name", ["apublish", "apositions"])
async def test_an_async_command_on_a_dead_server_is_a_broker_failure(
    broker: FakeServerBroker, name: str
) -> None:
    broker.server.connected = False
    with pytest.raises(BrokerConnectionError) as caught:
        await _operation(broker, name)
    assert isinstance(caught.value.__cause__, redis.ConnectionError)
    await broker.aclose()


def test_an_exhausted_command_pool_names_its_setting(
    broker: FakeServerBroker, caplog: pytest.LogCaptureFixture
) -> None:
    broker.failure = redis.exceptions.MaxConnectionsError("Too many connections")
    with pytest.raises(BrokerConnectionError, match="raise max_connections"):
        broker.publish("poll:1", refresh_envelope())
    [record] = logged(caplog, "next.realtime.redis.clients")
    assert record.levelname == "WARNING"


def test_an_error_of_the_command_itself_is_not_translated(
    broker: FakeServerBroker,
) -> None:
    broker.failure = redis.ResponseError("WRONGTYPE")
    with pytest.raises(redis.ResponseError):
        broker.publish("poll:1", refresh_envelope())


def test_positions_keep_an_epoch_whose_counter_is_gone(
    broker: FakeServerBroker,
) -> None:
    published = broker.publish("poll:1", refresh_envelope())
    broker.store.hdel("next:seq:{poll:1}", "seq")
    assert broker.positions(["poll:1"]) == {"poll:1": Position(published.epoch, 0)}


def test_the_keys_of_a_topic_share_one_cluster_slot() -> None:
    broker = _broker(PREFIX="app")
    seq, log = broker.topic_key("seq", "a:b"), broker.topic_key("log", "a:b")
    assert (seq, log) == ("app:seq:{a:b}", "app:log:{a:b}")
    assert key_slot(seq.encode()) == key_slot(log.encode())


class _FlatKeys(FakeServerBroker):
    def topic_key(self, kind: str, topic: str) -> str:
        return f"flat-{kind}-{topic}"


def test_an_override_of_topic_key_lays_out_every_stored_key() -> None:
    broker = _FlatKeys(fakeredis.FakeServer())
    first = broker.publish("poll:1", refresh_envelope())
    assert broker.store.hget("flat-seq-poll:1", "epoch") == first.epoch
    assert broker.store.llen("flat-log-poll:1") == 1
    assert broker.positions(["poll:1"]) == {"poll:1": Position(first.epoch, 1)}
    assert broker.replay("poll:1", Position(first.epoch, 0)).messages == (first,)


@pytest.mark.parametrize("operation", ["join_again", "join_another", "touch", "leave"])
def test_presence_heals_an_evicted_identified_set(operation: str) -> None:
    broker = FakeServerBroker(fakeredis.FakeServer(), schedule=silent_schedule)
    broker.join("room", "a", {"id": 1}, 30)
    broker.join("room", "b", {"id": 1}, 30)
    broker.store.delete(broker.topic_key("identified", "room"))
    if operation == "join_again":
        broker.join("room", "a", {"id": 2}, 30)
    elif operation == "join_another":
        broker.join("room", "c", {"id": 1}, 30)
    elif operation == "touch":
        assert broker.touch("room", "a", 30) is True
    else:
        broker.leave("room", "a")
    broker.leave("room", "a")
    broker.leave("room", "b")
    broker.leave("room", "c")
    assert broker.presence("room") == Presence(0)
    broker.join("room", "d", {"id": 3}, 30)
    assert broker.presence("room") == Presence(1, ({"id": 3},))


async def test_hundreds_of_streams_hold_one_connection_and_keep_publishing() -> None:
    broker = _broker(SUBSCRIBE_MAX_CONNECTIONS=1)
    async with AsyncExitStack() as stack:
        streams = [
            await stack.enter_async_context(
                broker.asubscribe([f"poll:{index}"], timeout=WAIT)
            )
            for index in range(150)
        ]
        assert len(broker.hubs.get().topics) == 150
        message = await broker.apublish("poll:0", refresh_envelope())
        assert await anext(streams[0]) == message
        replayed = await broker.areplay("poll:0", Position(message.epoch, 0))
        assert replayed.messages == (message,)
    await until_loop(lambda: not broker.hubs.get().topics)
    await broker.aclose()


def test_a_full_stream_pool_refuses_a_stream_and_keeps_publishing() -> None:
    broker = _broker(SUBSCRIBE_MAX_CONNECTIONS=3)
    with ExitStack() as stack:
        streams = [
            stack.enter_context(broker.subscribe([f"poll:{index}"], timeout=WAIT))
            for index in range(3)
        ]
        with (
            pytest.raises(BrokerConnectionError, match="SUBSCRIBE_MAX_CONNECTIONS"),
            broker.subscribe(["poll:late"], timeout=WAIT),
        ):
            pytest.fail("A refused subscription cannot enter the context")
        message = broker.publish("poll:0", refresh_envelope())
        assert next(streams[0]) == message
        assert broker.positions(["poll:0"])["poll:0"] == Position(message.epoch, 1)
        replayed = broker.replay("poll:0", Position(message.epoch, 0))
        assert replayed.messages == (message,)
