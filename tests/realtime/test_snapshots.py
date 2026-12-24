import asyncio
import itertools
import json
import logging
import math
import os
import threading
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from types import MappingProxyType

import fakeredis
import pytest
import redis
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ImproperlyConfigured
from django.test import AsyncRequestFactory, RequestFactory, override_settings

from next.caches import FORK
from next.partial import Envelope, Patch, Patches
from next.realtime import (
    BrokerConnectionError,
    InvalidMemberError,
    MemoryBroker,
    Message,
    Position,
    Presence,
    TopicStream,
)
from next.realtime.attendance import Attendance
from next.realtime.manager import broker_manager
from next.realtime.redis import presence as presence_module
from next.realtime.roster import (
    EVENT,
    PresenceSchedule,
    announce,
    counted,
    encode_member,
    presence_envelope,
    snapshot_message,
)
from next.realtime.signals import message_published
from next.realtime.socket import Handshake, TopicSocket
from next.testing import ManualClock, SseEvent, SseReader, capture_signals
from next.testing.realtime import MemoryPort, SocketTicket
from tests.support.realtime import (
    FakeServerBroker,
    InterleavedServerBroker,
    PlainBroker,
    ServerClock,
    issue_session_ticket,
    manual_schedule,
    refresh_envelope,
    silent_schedule,
)
from tests.support.waits import WAIT, until


TOPIC = "room:42"
WINDOW = 1.0
_HERE = "tests.realtime.test_snapshots"


def identify(user: object, topic: str) -> dict[str, object]:
    return {"handle": "alice", "email": "a@example.com"}


def skip_everything(message: Message) -> None:
    del message


@pytest.fixture()
def clock(server_clock: ServerClock) -> ServerClock:
    return server_clock


@pytest.fixture()
def server(clock: ServerClock) -> fakeredis.FakeServer:
    return fakeredis.FakeServer()


def _redis[B: FakeServerBroker](
    server: fakeredis.FakeServer, broker_class: type[B] = FakeServerBroker
) -> B:
    return broker_class(server, presence={"WINDOW": WINDOW}, schedule=manual_schedule)


def _memory() -> MemoryBroker:
    return MemoryBroker(presence={"WINDOW": WINDOW}, schedule=manual_schedule)


def _details(recorder) -> list[object]:
    return [
        event.kwargs["message"].envelope.ops[0].extras["detail"] for event in recorder
    ]


def test_snapshot_survives_the_death_of_the_process_owning_the_window(
    server, clock
) -> None:
    owner, other = _redis(server), _redis(server)
    owner.join(TOPIC, "c3", None, 30)
    owner.presence_schedule = PresenceSchedule(lambda _topic: None, threaded=False)
    other.join(TOPIC, "c2", None, 30)

    assert other.presence_schedule.pending() == ()
    clock.advance(WINDOW + 0.01)
    with capture_signals(message_published) as recorder:
        assert other.touch(TOPIC, "c2", 30)
        assert other.presence_schedule.pending() == (TOPIC,)
        clock.advance(WINDOW + 0.01)
        assert other.presence_schedule.run_due() == 1
    assert _details(recorder) == [{"count": 2}]
    owner.close()
    other.close()


def test_redis_snapshot_reads_and_publishes_in_one_script(
    server, clock, monkeypatch
) -> None:
    broker = _redis(server)

    def refuse(*_args: object) -> None:
        raise AssertionError

    monkeypatch.setattr(broker, "publish", refuse)
    monkeypatch.setattr(broker, "broadcast", refuse)
    with broker.subscribe([TOPIC], timeout=WAIT) as stream:
        broker.join(TOPIC, "a", {"id": 1}, 30)
        clock.advance(WINDOW + 0.01)
        broker.presence_schedule.run_due()
        message = next(stream)

    assert not message.numbered
    assert message.envelope.ops[0].extras["detail"] == {
        "count": 1,
        "members": [{"id": 1}],
    }
    assert broker.positions([TOPIC])[TOPIC].seq == 0
    broker.close()


def test_redis_snapshot_publishes_without_a_change_state(server) -> None:
    broker = _redis(server)
    with capture_signals(message_published) as recorder:
        broker.announce_presence(TOPIC)

    assert _details(recorder) == [{"count": 0}]
    broker.close()


@pytest.mark.parametrize(
    "members",
    [
        pytest.param([None, None], id="unnamed"),
        pytest.param([{"tags": [], "of": {}}, {"name": "a\nb"}, None], id="named"),
    ],
)
def test_redis_announcer_and_subscriber_hold_one_equal_snapshot(
    server, members: list[dict[str, object] | None]
) -> None:
    broker = _redis(server)
    for index, member in enumerate(members):
        broker.join(TOPIC, f"c{index}", member, 30)
    with (
        capture_signals(message_published) as recorder,
        broker.subscribe([TOPIC], timeout=WAIT) as stream,
    ):
        broker.announce_presence(TOPIC)
        received = next(stream)

    [event] = recorder
    assert received == event.kwargs["message"]
    assert received.envelope == presence_envelope(broker.presence(TOPIC))
    broker.close()


def test_redis_snapshot_carries_the_asset_version_of_its_publisher(
    server, monkeypatch
) -> None:
    broker = _redis(server)
    with broker.subscribe([TOPIC], timeout=WAIT) as stream:
        with monkeypatch.context() as patched:
            patched.setattr(presence_module, "asset_version", lambda: "publisher")
            broker.announce_presence(TOPIC)
        assert next(stream).envelope.version == "publisher"
    broker.close()


def test_redis_keys_extend_only_once_half_their_span_is_left(server, clock) -> None:
    broker = _redis(server)
    key = broker.topic_key("presence", TOPIC)
    broker.join(TOPIC, "a", None, 30)

    assert broker.store.pttl(key) == 60_000
    clock.advance(10)
    broker.touch(TOPIC, "a", 30)
    assert broker.store.pttl(key) == 50_000
    clock.advance(25)
    broker.touch(TOPIC, "a", 30)
    assert broker.store.pttl(key) == 60_000
    broker.close()


async def test_redis_registers_a_script_once_per_client(server, monkeypatch) -> None:
    broker = _redis(server)
    await broker.apresence(TOPIC)
    registered: list[str] = []
    for client in broker.clients:
        register = client.register_script

        def spy(script: str, register=register) -> object:
            registered.append(script)
            return register(script)

        monkeypatch.setattr(client, "register_script", spy)
    for _ in range(3):
        broker.join(TOPIC, "a", None, 30)
        await broker.ajoin(TOPIC, "b", None, 30)
        await broker.apresence(TOPIC)

    assert len(registered) == 2
    assert len(set(registered)) == 1
    await broker.aclose()


_CALLS: dict[str, tuple[object, ...]] = {
    "publish": (refresh_envelope(),),
    "replay": (Position("e1", 1),),
    "join": ("a", None, 30),
    "touch": ("a", 30),
    "leave": ("a",),
    "presence": (),
    "announce_presence": (),
}


@pytest.mark.parametrize(
    "failure",
    [
        redis.exceptions.ReadOnlyError("READONLY You can't write against a replica."),
        redis.exceptions.OutOfMemoryError("OOM command not allowed"),
        redis.exceptions.ClusterDownError("CLUSTERDOWN The cluster is down"),
        redis.exceptions.TryAgainError("TRYAGAIN Multiple keys request"),
    ],
    ids=["readonly", "oom", "clusterdown", "tryagain"],
)
@pytest.mark.parametrize("method", sorted(_CALLS))
async def test_redis_reports_an_unavailable_server_as_a_broker_failure(
    server, method: str, failure: Exception
) -> None:
    broker = _redis(server)
    broker.failure = failure
    with pytest.raises(BrokerConnectionError) as caught:
        getattr(broker, method)(TOPIC, *_CALLS[method])
    assert caught.value.__cause__ is failure
    with pytest.raises(BrokerConnectionError) as caught:
        await getattr(broker, f"a{method}")(TOPIC, *_CALLS[method])
    assert caught.value.__cause__ is failure
    broker.failure = None
    await broker.aclose()


def test_redis_leaves_a_script_error_untranslated(server) -> None:
    broker = _redis(server)
    broker.failure = redis.ResponseError("ERR user_script:1: Script attempted")

    with pytest.raises(redis.ResponseError):
        broker.leave(TOPIC, "a")
    broker.close()


def test_redis_broadcast_reaches_subscribers_unnumbered(server) -> None:
    broker = _redis(server)
    with broker.subscribe([TOPIC], timeout=WAIT) as stream:
        sent = broker.broadcast(TOPIC, refresh_envelope())
        received = next(stream)

    assert received == sent
    assert not received.numbered
    assert broker.positions([TOPIC])[TOPIC].seq == 0
    broker.close()


def test_broker_without_a_fan_out_refuses_to_broadcast() -> None:
    broker = PlainBroker()

    with pytest.raises(NotImplementedError, match="PlainBroker has no unnumbered"):
        broker.broadcast(TOPIC, refresh_envelope())
    assert broker.positions([TOPIC])[TOPIC].seq == 0


def test_announce_broadcasts_a_custom_broker_snapshot() -> None:
    broker = _memory()
    broker.join(TOPIC, "a", None, 30)
    with (
        capture_signals(message_published) as recorder,
        broker.subscribe([TOPIC], timeout=WAIT) as stream,
    ):
        announce(broker, TOPIC)
        message = next(stream)

    assert not message.numbered
    assert _details(recorder) == [{"count": 1}]


def test_failed_snapshot_is_queued_again_after_the_retry(clock, caplog) -> None:
    attempts: list[str] = []

    def flaky(topic: str) -> None:
        attempts.append(topic)
        if len(attempts) == 1:
            raise ConnectionError(topic)

    schedule = PresenceSchedule(flaky, threaded=False, retry=5)
    schedule.schedule("room:1", 0)

    assert schedule.run_due() == 1
    assert schedule.pending() == ("room:1",)
    assert schedule.run_due() == 0
    clock.advance(5)
    assert schedule.run_due() == 1
    assert schedule.pending() == ()
    assert attempts == ["room:1", "room:1"]
    assert "Could not publish the presence" in caplog.text


def test_failed_snapshot_is_not_queued_twice_or_after_close() -> None:
    def fail(topic: str) -> None:
        raise ConnectionError(topic)

    schedule = PresenceSchedule(fail, threaded=False, retry=5)
    schedule.schedule("room:1", 0)
    schedule.schedule("room:1", 0)

    assert schedule.pending() == ("room:1",)
    assert schedule.run_due() == 1
    assert schedule.pending() == ("room:1",)
    schedule.close()
    schedule._again("room:1")
    assert schedule.pending() == ()


def test_rescheduling_a_topic_keeps_its_earlier_deadline() -> None:
    published: list[str] = []
    with ManualClock():
        schedule = PresenceSchedule(published.append, threaded=False)
        schedule.schedule("room:1", 10)
        schedule.schedule("room:1", 5)

        assert schedule.pending() == ("room:1",)
        assert schedule.run_due(5) == 1
    assert published == ["room:1"]


def test_closing_a_schedule_publishes_what_is_pending(caplog) -> None:
    published: list[str] = []

    def publish(topic: str) -> None:
        if topic == "room:bad":
            raise ConnectionError(topic)
        published.append(topic)

    schedule = PresenceSchedule(publish, threaded=False)
    schedule.schedule("room:2", 9)
    schedule.schedule("room:1", 5)
    schedule.schedule("room:bad", 7)
    schedule.schedule("room:1", 8)
    schedule.close()

    assert published == ["room:1", "room:2"]
    assert schedule.pending() == ()
    assert "Could not publish the presence of 'room:bad'" in caplog.text


def test_fork_hook_resets_every_broker_schedule(server, clock) -> None:
    known = set(threading.enumerate())
    memory = MemoryBroker()
    remote = FakeServerBroker(server)
    memory.presence_schedule.schedule(TOPIC, 60)
    remote.presence_schedule.schedule(TOPIC, 60)
    until(lambda: len(clock.armed) == 2)
    orphaned = set(threading.enumerate()) - known

    FORK.move()

    assert memory.presence_schedule.pending() == ()
    assert remote.presence_schedule.pending() == ()
    memory.close()
    remote.close()
    # A forked child has no parent threads, so the ones the move orphaned wake here.
    clock.advance(60)
    assert len(orphaned) == 2
    for thread in orphaned:
        thread.join(WAIT)
        assert not thread.is_alive()


@pytest.mark.skipif(not hasattr(os, "fork"), reason="the platform cannot fork")
@pytest.mark.filterwarnings("ignore:This process .* is multi-threaded")
def test_forked_child_publishes_its_own_snapshots() -> None:
    broker = MemoryBroker(presence={"WINDOW": 0.05})
    broker.join("room:parent", "p", None, 30)
    broker.presence_schedule.schedule("room:parent", 60)
    reader, writer = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(reader)
        schedule = broker.presence_schedule
        state = [schedule._thread is None, schedule.pending() == ()]
        with broker.subscribe(["room:child"], timeout=5) as stream:
            broker.join("room:child", "c", None, 30)
            message = next(stream)
        state.append(message is not None)
        os.write(writer, json.dumps(state).encode())
        os._exit(0)
    os.close(writer)
    with os.fdopen(reader) as pipe:
        state = json.loads(pipe.read())
    os.waitpid(pid, 0)
    broker.close()

    assert state == [True, True, True]


class _FlakyBroker(MemoryBroker):
    def leave(self, topic: str, connection: str) -> None:
        if topic == "room:1":
            raise BrokerConnectionError(topic)
        super().leave(topic, connection)


async def test_leave_logs_a_failed_topic_and_leaves_the_others(caplog) -> None:
    broker = _FlakyBroker(schedule=silent_schedule)
    members = {"room:1": None, "room:2": None}
    attendance = Attendance(broker, members, heartbeat=1)
    attendance.join()
    with caplog.at_level(logging.WARNING, logger="next.realtime.attendance"):
        attendance.leave()

    assert broker.presence("room:2") == Presence(0)
    assert "Could not leave the presence of 'room:1'" in caplog.text
    caplog.clear()
    await attendance.ajoin()
    await attendance.aleave()
    assert broker.presence("room:2") == Presence(0)
    assert "Could not leave the presence of 'room:1'" in caplog.text


def test_encode_member_reads_any_mapping() -> None:
    member = MappingProxyType({"b": MappingProxyType({"c": 1}), "a": [1]})

    assert encode_member(member, 64) == '{"a":[1],"b":{"c":1}}'
    with pytest.raises(InvalidMemberError, match="JSON cannot carry"):
        encode_member({"tags": {"x"}}, 64)


@pytest.mark.parametrize(
    "envelope",
    [
        refresh_envelope(),
        Patches(None).refresh(zone="a").refresh(zone="b").envelope(),
        presence_envelope(Presence(2)),
    ],
    ids=["other-op", "two-ops", "no-members"],
)
def test_counted_leaves_a_message_without_members_as_it_is(envelope) -> None:
    message = Message(TOPIC, 0, envelope, 1.0)

    assert counted(message) is message


def test_counted_cuts_the_members_of_a_numbered_snapshot() -> None:
    snapshot = snapshot_message(TOPIC, Presence(2, ({"id": 1},)), 1.0)
    message = Message(TOPIC, 3, snapshot.envelope, 1.0, "e1")

    cut = counted(message)
    assert (cut.seq, cut.epoch) == (3, "e1")
    (op,) = cut.envelope.ops
    assert op.extras == {"name": EVENT, "detail": {"count": 2}}


def test_counted_cuts_the_members_of_each_presence_event_among_other_ops() -> None:
    named = presence_envelope(Presence(2, ({"id": 1},))).ops[0]
    extra = Patch(op="event", extras={"name": EVENT, "detail": {"count": 1, "x": 1}})
    other = refresh_envelope().ops[0]
    envelope = Envelope(version="v1", ops=(other, named, extra, named))
    message = Message(TOPIC, 4, envelope, 1.0, "e1")

    ops = counted(message).envelope.ops
    assert ops[0] is other
    assert ops[2] is extra
    assert [op.extras["detail"] for op in ops[1::2]] == [{"count": 2}] * 2


def test_counted_cuts_the_members_and_keeps_the_count() -> None:
    message = snapshot_message(TOPIC, Presence(2, ({"id": 1},)), 1.0)

    (op,) = counted(message).envelope.ops
    assert op.extras == {"name": EVENT, "detail": {"count": 2}}


def test_unnumbered_message_round_trips_without_a_position() -> None:
    message = Message(TOPIC, 0, refresh_envelope(), 1.5)
    data = message.as_dict()

    assert {"seq", "epoch"}.isdisjoint(data)
    assert Message.from_dict(data) == message
    assert not message.numbered


@pytest.mark.parametrize("option", [None, 0, 1.5, ["x"]])
def test_stream_refuses_a_presence_of_another_type(option: object) -> None:
    request = RequestFactory().get("/rooms/1/stream/")

    with pytest.raises(ImproperlyConfigured, match="presence= takes a bool"):
        TopicStream(request, TOPIC, presence=option)


def test_asgi_stream_refuses_presence_on_a_configured_broker_without_it(
    monkeypatch,
) -> None:
    request = AsyncRequestFactory().get("/rooms/1/stream/")
    backend = {"BACKEND": "tests.support.realtime.PlainBroker"}
    monkeypatch.setattr(broker_manager, "_backend", None)
    with (
        override_settings(NEXT_FRAMEWORK={"REALTIME": {"BROKER": backend}}),
        pytest.raises(ImproperlyConfigured, match="keeps no presence"),
    ):
        TopicStream(request, TOPIC, presence=True)
    assert broker_manager._backend is None
    monkeypatch.setattr(broker_manager, "_backend", PlainBroker())
    with pytest.raises(ImproperlyConfigured, match="keeps no presence"):
        TopicStream(request, TOPIC, presence=True)


@pytest.fixture()
def memory(monkeypatch) -> Iterator[MemoryBroker]:
    broker = _memory()
    monkeypatch.setattr(broker_manager, "_backend", broker)
    yield broker
    broker.close()


@pytest.fixture()
def sync_stream(clock, memory) -> Iterator[Callable[..., SseReader]]:
    with ExitStack() as opened:

        def open_stream(presence: object, **options: object) -> SseReader:
            request = RequestFactory().get("/rooms/1/stream/")
            request.user = AnonymousUser()
            stream = TopicStream(request, TOPIC, presence=presence, **options)
            events = opened.enter_context(SseReader(stream))
            assert next(events).event == "next-hello"
            return events

        yield open_stream


def _detail(event: SseEvent) -> object:
    (op,) = event.json()["ops"]
    assert op["name"] == EVENT
    return op["detail"]


@pytest.mark.django_db()
def test_sse_snapshot_after_hello_is_an_event_without_id_or_seq(sync_stream) -> None:
    event = next(sync_stream(True))

    assert event.event == "next-patches"
    assert event.id is None
    assert {"seq", "epoch"}.isdisjoint(event.json())
    assert event.json()["topic"] == TOPIC
    assert _detail(event) == {"count": 1}


@pytest.mark.django_db()
def test_sse_shows_members_only_to_an_identifying_stream(memory, sync_stream) -> None:
    counting = sync_stream(True)
    assert _detail(next(counting)) == {"count": 1}
    naming = sync_stream(f"{_HERE}.identify")
    assert _detail(next(naming)) == {"count": 2, "members": [identify(None, TOPIC)]}
    plain = sync_stream(False)
    memory.presence_schedule.run_due(math.inf)

    member = [identify(None, TOPIC)]
    assert _detail(next(counting)) == {"count": 2}
    assert _detail(next(naming)) == {"count": 2, "members": member}
    assert _detail(next(plain)) == {"count": 2}


@pytest.mark.django_db()
def test_sse_snapshot_skips_the_subscriber_transform(sync_stream) -> None:
    iterator = sync_stream(True, transform=skip_everything)

    assert _detail(next(iterator)) == {"count": 1}


async def test_asgi_snapshot_after_hello_hides_the_members_of_a_count_stream(
    memory,
) -> None:
    memory.join(TOPIC, "other", identify(None, TOPIC), 30)
    request = AsyncRequestFactory().get("/rooms/1/stream/")
    request.user = AnonymousUser()
    stream = TopicStream(
        request, TOPIC, presence=True, transform=skip_everything, heartbeat_seconds=5
    )
    source = stream._async_messages(memory)
    await anext(source)
    snapshot = await anext(source)
    memory.presence_schedule.schedule(TOPIC, 0)
    memory.leave(TOPIC, "other")
    memory.presence_schedule.run_due(math.inf)
    live = await anext(source)
    await source.aclose()
    assert isinstance(snapshot, Message)
    assert not snapshot.numbered
    assert snapshot.envelope.ops[0].extras["detail"] == {"count": 2}
    assert isinstance(live, Message)
    assert live.envelope.ops[0].extras["detail"] == {"count": 1}


async def _ws_open(port: MemoryPort, issued: SocketTicket, broker) -> asyncio.Task:
    handshake = Handshake(issued.credential, AnonymousUser(), None)
    socket = TopicSocket(port, handshake, broker=broker, heartbeat=60)
    task = asyncio.create_task(socket.serve(port.inbound()))
    port.push_json(issued.subscribe_frame())
    async with asyncio.timeout(5):
        assert (await port.receive_json())["type"] == "hello"
    return task


async def _ws_detail(port: MemoryPort) -> object:
    async with asyncio.timeout(5):
        frame = await port.receive_json()
    assert frame["type"] == "patches"
    assert {"seq", "epoch"}.isdisjoint(frame["data"])
    (op,) = frame["data"]["ops"]
    return op["detail"]


@pytest.fixture()
def tickets(transactional_db: None) -> list[SocketTicket]:
    return [
        issue_session_ticket((TOPIC,), presence=True),
        issue_session_ticket((TOPIC,), presence=f"{_HERE}.identify"),
        issue_session_ticket((TOPIC,), transform_ref=f"{_HERE}.skip_everything"),
    ]


@pytest.mark.django_db(transaction=True)
async def test_websocket_shows_members_only_to_an_identifying_ticket(
    tickets: list[SocketTicket],
) -> None:
    broker = _memory()
    ports = [MemoryPort(), MemoryPort(), MemoryPort()]
    tasks = [await _ws_open(ports[0], tickets[0], broker)]
    first = await _ws_detail(ports[0])
    tasks.append(await _ws_open(ports[1], tickets[1], broker))
    second = await _ws_detail(ports[1])
    tasks.append(await _ws_open(ports[2], tickets[2], broker))
    broker.presence_schedule.run_due(math.inf)
    live = [await _ws_detail(port) for port in ports]
    for port, task in zip(ports, tasks, strict=True):
        port.disconnect()
        async with asyncio.timeout(5):
            await task
    member = [identify(None, TOPIC)]
    assert [first, second, *live] == [
        {"count": 1},
        {"count": 2, "members": member},
        {"count": 2},
        {"count": 2, "members": member},
        {"count": 2},
    ]


@pytest.mark.parametrize(
    "malformed",
    ["not json", "[1]", '{"id":NaN}', '{"id":"\\ud800"}'],
    ids=["garbage", "array", "nan", "surrogate"],
)
def test_redis_snapshot_skips_a_malformed_member_and_keeps_the_others(
    server, clock: ServerClock, malformed: str, caplog
) -> None:
    broker = _redis(server)
    broker.join(TOPIC, "a", {"id": 1}, 30)
    now = clock.now() * 1000
    broker.store.zadd(broker.topic_key("attendees", TOPIC), {malformed: now + 30_000})
    broker.store.zadd(broker.topic_key("order", TOPIC), {malformed: now})

    assert broker.presence(TOPIC) == Presence(2, ({"id": 1},))
    assert "Skipped a malformed presence member" in caplog.text
    broker.close()


@pytest.mark.parametrize(
    ("steps", "order"),
    [
        pytest.param([("a", 2), ("b", 1)], [2, 1], id="one-millisecond"),
        pytest.param([("a", 2), ("b", 1), ("a", None), ("a", 2)], [1, 2], id="rejoin"),
        pytest.param([("a", 2), ("b", 1), ("c", 2)], [2, 1], id="second-connection"),
    ],
)
def test_redis_presence_lists_members_in_arrival_order_on_a_frozen_clock(
    server, steps: list[tuple[str, int | None]], order: list[int]
) -> None:
    broker = _redis(server)
    for connection, member in steps:
        if member is None:
            broker.leave(TOPIC, connection)
        else:
            broker.join(TOPIC, connection, {"id": member}, 30)

    assert [member["id"] for member in broker.presence(TOPIC).members] == order
    broker.close()


def _lasting(broker: FakeServerBroker) -> dict[str, int]:
    return {key: broker.store.pttl(key) for key in broker.store.scan_iter("next:*")}


def _expiring(broker: FakeServerBroker) -> None:
    lasting = _lasting(broker)
    assert lasting
    assert all(left > 0 for left in lasting.values()), lasting


def _unnamed(broker: FakeServerBroker, clock: ServerClock) -> None:
    broker.join(TOPIC, "a", None, 30)
    _expiring(broker)
    broker.leave(TOPIC, "a")


def _named(broker: FakeServerBroker, clock: ServerClock) -> None:
    broker.join(TOPIC, "a", {"id": 1}, 30)
    _expiring(broker)
    assert broker.touch(TOPIC, "a", 30)
    _expiring(broker)
    broker.leave(TOPIC, "a")


def _switching(broker: FakeServerBroker, clock: ServerClock) -> None:
    broker.join(TOPIC, "a", None, 30)
    broker.join(TOPIC, "a", {"id": 1}, 30)
    _expiring(broker)
    broker.join(TOPIC, "a", {"id": 2}, 30)
    broker.join(TOPIC, "a", None, 30)
    _expiring(broker)
    broker.leave(TOPIC, "a")


def _lapsing(broker: FakeServerBroker, clock: ServerClock) -> None:
    broker.join(TOPIC, "a", {"id": 1}, 1)
    broker.join(TOPIC, "b", None, 30)
    clock.advance(2)
    assert not broker.touch(TOPIC, "a", 30)
    _expiring(broker)
    broker.leave(TOPIC, "b")


def _persisted(broker: FakeServerBroker, clock: ServerClock) -> None:
    broker.join(TOPIC, "a", None, 30)
    broker.store.persist(broker.topic_key("state", TOPIC))
    broker.leave(TOPIC, "a")


@pytest.mark.parametrize(
    "scenario", [_unnamed, _named, _switching, _lapsing, _persisted]
)
def test_redis_presence_keys_always_expire_and_vanish_once_the_topic_empties(
    server, clock, scenario: Callable[[FakeServerBroker, ServerClock], None]
) -> None:
    broker = _redis(server)
    scenario(broker, clock)
    _expiring(broker)
    clock.advance(WINDOW + 0.01)
    broker.presence_schedule.run_due()
    _expiring(broker)

    clock.advance(120)
    assert _lasting(broker) == {}
    broker.close()


@pytest.mark.parametrize("moment", ["before", "after"])
def test_redis_snapshots_of_two_brokers_end_on_the_latest_change(
    server, moment: str
) -> None:
    first = _redis(server, InterleavedServerBroker)
    second, watcher = _redis(server), _redis(server)
    first.join(TOPIC, "a", {"id": 1}, 30)

    def intrude() -> None:
        second.join(TOPIC, "b", {"id": 2}, 30)
        second.announce_presence(TOPIC)

    setattr(first, moment, intrude)
    with watcher.subscribe([TOPIC], timeout=WAIT) as stream:
        first.announce_presence(TOPIC)
        last = watcher.broadcast(TOPIC, refresh_envelope())
        received = list(itertools.takewhile(lambda message: message != last, stream))

    latest = received[-1].envelope.ops[0].extras["detail"]
    assert latest["count"] == 2
    assert latest == watcher.presence(TOPIC).as_detail()
    for broker in (first, second, watcher):
        broker.close()


def test_last_leave_under_a_dead_window_announces_once_it_closes(server, clock) -> None:
    owner, other = _redis(server), _redis(server)
    owner.join(TOPIC, "a", None, 30)
    owner.leave(TOPIC, "a")
    owner.presence_schedule = PresenceSchedule(lambda _topic: None, threaded=False)
    other.join(TOPIC, "b", None, 30)
    other.join(TOPIC, "c", None, 30)
    other.leave(TOPIC, "b")
    assert other.presence_schedule.pending() == ()

    other.leave(TOPIC, "c")
    assert other.presence_schedule.pending() == (TOPIC,)
    with capture_signals(message_published) as recorder:
        assert other.presence_schedule.run_due() == 0
        clock.advance(WINDOW)
        assert other.presence_schedule.run_due() == 1
    assert _details(recorder) == [{"count": 0}]
    owner.close()
    other.close()


def test_last_leave_under_a_live_window_announces_the_change_once(
    server, clock
) -> None:
    owner, other = _redis(server), _redis(server)
    owner.join(TOPIC, "a", None, 30)
    other.join(TOPIC, "b", None, 30)
    owner.leave(TOPIC, "a")
    other.leave(TOPIC, "b")
    clock.advance(WINDOW)
    with capture_signals(message_published) as recorder:
        assert owner.presence_schedule.run_due() >= 1
        assert other.presence_schedule.run_due() == 1
    assert _details(recorder) == [{"count": 0}]
    owner.close()
    other.close()


@pytest.mark.django_db()
def test_sse_cuts_the_members_of_a_numbered_presence_event(memory, sync_stream) -> None:
    counting = sync_stream(False)
    naming = sync_stream(f"{_HERE}.identify")
    next(naming)
    envelope = presence_envelope(Presence(1, ({"id": 7},)))
    memory.publish(TOPIC, envelope)

    assert _detail(next(counting)) == {"count": 1}
    assert _detail(next(naming)) == {"count": 1, "members": [{"id": 7}]}
