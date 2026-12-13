import asyncio
import json
import threading
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from dataclasses import fields
from functools import partial
from unittest.mock import patch

import pytest
from asgiref.sync import sync_to_async
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import AnonymousUser
from django.dispatch import Signal
from django.test import override_settings

from next.realtime import Upstream, checks, handlers, socket as socket_module
from next.realtime.access import AccessCheck, SocketAccessCheck, TopicAuthorizer
from next.realtime.backends import MemoryBroker
from next.realtime.frames import Close
from next.realtime.handlers import HandlerRegistry, on
from next.realtime.pool import handler_pool
from next.realtime.signals import upstream_received, upstream_rejected
from next.realtime.socket import Handshake, SocketClock, TopicSocket
from next.realtime.tickets import TicketClaims
from next.testing import SignalRecorder, capture_signals
from next.testing.realtime import MemoryPort, SocketTicket
from tests.support.realtime import ServerClock, issue_session_ticket, signed_in_session
from tests.support.waits import until_loop


_GRANTS = {"room": True}
_SEEN: list[tuple[str, object, str, bool]] = []


def _room_authorizer(_user: object, topic: str) -> bool:
    return _GRANTS["room"] and topic.startswith("room:")


_AUTHORIZER = "tests.realtime.test_upstream._room_authorizer"


@pytest.fixture(autouse=True)
def registry() -> Iterator[HandlerRegistry]:
    fresh = HandlerRegistry()
    _GRANTS["room"] = True
    _SEEN.clear()
    with (
        patch.object(handlers, "handler_registry", fresh),
        patch.object(checks, "handler_registry", fresh),
    ):
        yield fresh


def _register() -> None:
    @on("room:{room}", "typing")
    def typing(upstream: Upstream) -> None:
        main = threading.current_thread() is threading.main_thread()
        _SEEN.append((upstream.name, upstream.data, upstream.params["room"], main))

    @on("room:{room}", "cursor")
    async def cursor(upstream: Upstream) -> None:
        _SEEN.append((upstream.name, upstream.data, upstream.connection, False))

    @on("room:{room}", "boom")
    def boom(upstream: Upstream) -> None:
        msg = "handler failed"
        raise RuntimeError(msg)


@pytest.fixture()
def ticket(transactional_db: None) -> SocketTicket:
    return issue_session_ticket(authorizer_ref=_AUTHORIZER)


@pytest.fixture()
def tickets(transactional_db: None) -> list[SocketTicket]:
    return [issue_session_ticket(authorizer_ref=_AUTHORIZER) for _ in range(2)]


class _Rechecking(TopicSocket):
    def access_check(
        self, claims: TicketClaims, authorizer: TopicAuthorizer | None
    ) -> AccessCheck:
        return SocketAccessCheck(
            claims.topics,
            authorizer=authorizer,
            session_key=self.handshake.credential,
            user=self.handshake.user,
            interval=0,
        )


def _socket(
    port: MemoryPort,
    ticket: SocketTicket,
    *,
    recheck: bool = False,
    clock: Callable[[], float] = time.monotonic,
    socket_class: type[TopicSocket] = TopicSocket,
) -> TopicSocket:
    handshake = Handshake(ticket.credential, AnonymousUser(), None)
    chosen = _Rechecking if recheck else socket_class
    return chosen(
        port,
        handshake,
        broker=MemoryBroker(),
        heartbeat=60,
        clock=SocketClock(monotonic=clock),
    )


async def _frame(port: MemoryPort) -> dict[str, object]:
    async with asyncio.timeout(5):
        return await port.receive_json()


async def _open(
    port: MemoryPort,
    ticket: SocketTicket,
    *,
    recheck: bool = False,
    clock: Callable[[], float] = time.monotonic,
    socket_class: type[TopicSocket] = TopicSocket,
) -> tuple[TopicSocket, asyncio.Task[None]]:
    socket = _socket(
        port, ticket, recheck=recheck, clock=clock, socket_class=socket_class
    )
    task = asyncio.create_task(socket.serve(port.inbound()))
    port.push_json(ticket.subscribe_frame())
    assert (await _frame(port))["type"] == "hello"
    return socket, task


async def _close(port: MemoryPort, task: asyncio.Task[None]) -> None:
    port.disconnect()
    async with asyncio.timeout(5):
        await task


def _up(name: str, data: object = None, *, topic: str = "room:42", **extra: object):
    return {"type": "up", "topic": topic, "name": name, "data": data, **extra}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("frame", "expected"),
    [
        (_up("typing", {"on": True}, id="1"), {"type": "ack", "id": "1", "ok": True}),
        (_up("cursor", [1, 2], id="2"), {"type": "ack", "id": "2", "ok": True}),
        (
            _up("typing", topic="room:7", id="3"),
            {"type": "ack", "id": "3", "ok": False, "error": "topic"},
        ),
        (
            _up("nobody", id="4"),
            {"type": "ack", "id": "4", "ok": False, "error": "unknown"},
        ),
        (
            _up("boom", id="5"),
            {"type": "ack", "id": "5", "ok": False, "error": "internal"},
        ),
        (
            _up("typing", "x" * 20000, id="6"),
            {"type": "ack", "id": "6", "ok": False, "error": "too_big"},
        ),
    ],
)
async def test_event_with_an_id_is_acknowledged(
    frame: dict[str, object], expected: dict[str, object], ticket: SocketTicket
) -> None:
    _register()
    port = MemoryPort()
    _, task = await _open(port, ticket)
    port.push_json(frame)
    assert await _frame(port) == expected
    await _close(port, task)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("slack", "error"), [(0, None), (-1, "too_big")])
async def test_frame_of_exactly_max_bytes_is_delivered(
    slack: int, error: str | None, ticket: SocketTicket
) -> None:
    _register()
    frame = _up("typing", {"on": True}, id="1")
    max_bytes = len(json.dumps(frame).encode()) + slack
    limits = {"REALTIME": {"UPSTREAM": {"MAX_BYTES": max_bytes}}}
    with override_settings(NEXT_FRAMEWORK=limits):
        port = MemoryPort()
        _, task = await _open(port, ticket)
        port.push_json(frame)
        ack = await _frame(port)
        await _close(port, task)
    assert ack.get("error") == error
    assert ack["ok"] is (error is None)
    assert bool(_SEEN) is (error is None)


@pytest.mark.django_db(transaction=True)
async def test_sync_and_async_handlers_get_the_event_and_its_connection(
    ticket: SocketTicket,
) -> None:
    _register()
    port = MemoryPort()
    socket, task = await _open(port, ticket)
    port.push_json(_up("typing", {"on": True}, id="1"))
    await _frame(port)
    port.push_json(_up("cursor", {"x": 3}, id="2"))
    await _frame(port)
    await _close(port, task)
    assert [
        ("typing", {"on": True}, "42", False),
        ("cursor", {"x": 3}, socket.connection_id, False),
    ] == _SEEN


@pytest.mark.django_db(transaction=True)
async def test_hello_names_the_connection_a_handler_sees(ticket: SocketTicket) -> None:
    _register()
    port = MemoryPort()
    socket = _socket(port, ticket)
    task = asyncio.create_task(socket.serve(port.inbound()))
    port.push_json(ticket.subscribe_frame())
    hello = await _frame(port)
    port.push_json(_up("cursor", {"x": 1}, id="1"))
    await _frame(port)
    await _close(port, task)
    assert hello["connection"] == socket.connection_id
    assert [("cursor", {"x": 1}, hello["connection"], False)] == _SEEN


@pytest.mark.django_db(transaction=True)
async def test_two_sockets_of_one_session_get_distinct_connections(
    ticket: SocketTicket,
) -> None:
    seen: list[object] = []
    for _ in range(2):
        port = MemoryPort()
        socket = _socket(port, ticket)
        task = asyncio.create_task(socket.serve(port.inbound()))
        port.push_json(ticket.subscribe_frame())
        seen.append((await _frame(port))["connection"])
        await _close(port, task)
    first, second = seen
    assert isinstance(first, str)
    assert first
    assert first != second


class _Unacked(TopicSocket):
    """Flag the handled event without an id, since no ack tells a test it ran."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.unacked = asyncio.Event()

    async def handle(self, upstream: Upstream) -> bool:
        served = await super().handle(upstream)
        if upstream.data == 1:
            self.unacked.set()
        return served


@pytest.mark.django_db(transaction=True)
async def test_event_without_an_id_gets_no_ack(ticket: SocketTicket) -> None:
    _register()
    port = MemoryPort()
    socket, task = await _open(port, ticket, socket_class=_Unacked)
    port.push_json(_up("typing", 1))
    port.push_json(_up("nobody", 2))
    port.push_json(_up("typing", 3, topic="room:9"))
    port.push_json(_up("typing", 4, id="last"))
    assert await _frame(port) == {"type": "ack", "id": "last", "ok": True}
    async with asyncio.timeout(5):
        assert isinstance(socket, _Unacked)
        await socket.unacked.wait()
    await _close(port, task)
    assert sorted(entry[1] for entry in _SEEN) == [1, 4]
    assert len(port.sent) == 2


@pytest.mark.django_db(transaction=True)
async def test_refused_authorizer_answers_denied_and_closes(
    ticket: SocketTicket,
) -> None:
    _register()
    port = MemoryPort()
    _, task = await _open(port, ticket, recheck=True)
    _GRANTS["room"] = False
    port.push_json(_up("typing", id="1"))
    assert await _frame(port) == {
        "type": "ack",
        "id": "1",
        "ok": False,
        "error": "denied",
    }
    assert await _frame(port) == {"type": "error", "code": "auth"}
    async with asyncio.timeout(5):
        await task
    assert port.close_code == Close.TOPIC_DENIED
    assert _SEEN == []


@pytest.mark.django_db(transaction=True)
async def test_refused_event_without_an_id_still_closes(ticket: SocketTicket) -> None:
    _register()
    port = MemoryPort()
    _, task = await _open(port, ticket, recheck=True)
    _GRANTS["room"] = False
    port.push_json(_up("typing"))
    assert await _frame(port) == {"type": "error", "code": "auth"}
    async with asyncio.timeout(5):
        await task
    assert port.close_code == Close.TOPIC_DENIED


@pytest.mark.django_db(transaction=True)
async def test_event_before_hello_waits_for_the_grant(ticket: SocketTicket) -> None:
    _register()
    port = MemoryPort()
    socket = _socket(port, ticket)
    task = asyncio.create_task(socket.serve(port.inbound()))
    port.push_json(ticket.subscribe_frame())
    port.push_json(_up("typing", id="1"))
    frames = [await _frame(port), await _frame(port)]
    assert {frame["type"] for frame in frames} == {"hello", "ack"}
    await _close(port, task)


_TIGHT = {"REALTIME": {"UPSTREAM": {"RATE": 0.001, "BURST": 2}}}


@pytest.mark.django_db(transaction=True)
async def test_empty_bucket_refuses_and_three_refusals_close_with_4429(
    ticket: SocketTicket,
) -> None:
    _register()
    with override_settings(NEXT_FRAMEWORK=_TIGHT):
        port = MemoryPort()
        _, task = await _open(port, ticket)
        port.push_json(_up("typing", id="1"))
        port.push_json(_up("typing", id="2"))
        accepted = [await _frame(port), await _frame(port)]
        port.push_json(_up("typing", id="3"))
        port.push_json(_up("typing"))
        port.push_json(_up("typing", id="5"))
        refused = [await _frame(port) for _ in range(3)]
        async with asyncio.timeout(5):
            await task
    assert sorted(accepted, key=lambda frame: str(frame["id"])) == [
        {"type": "ack", "id": "1", "ok": True},
        {"type": "ack", "id": "2", "ok": True},
    ]
    assert refused == [
        {"type": "ack", "id": "3", "ok": False, "error": "limit"},
        {"type": "error", "code": "limit"},
        {"type": "error", "code": "limit"},
    ]
    assert port.close_code == Close.RATE_LIMITED


@pytest.mark.django_db(transaction=True)
async def test_admitted_frame_resets_the_strikes(
    clock: ServerClock, ticket: SocketTicket
) -> None:
    _register()
    refill = [False, False, False, True, False, False, True]
    limits = {"REALTIME": {"UPSTREAM": {"RATE": 1, "BURST": 1}}}
    with override_settings(NEXT_FRAMEWORK=limits):
        port = MemoryPort()
        _, task = await _open(port, ticket, clock=clock)
        received = []
        for index, wait in enumerate(refill):
            if wait:
                clock.now += 1
            port.push_json(_up("typing", id=str(index)))
            received.append((await _frame(port))["ok"])
        await _close(port, task)
    assert port.close_code is None
    assert received == [True, False, False, True, False, False, True]


@pytest.mark.django_db(transaction=True)
async def test_pong_and_unsupported_frames_draw_tokens(ticket: SocketTicket) -> None:
    limits = {"REALTIME": {"UPSTREAM": {"RATE": 0.001, "BURST": 1}}}
    with override_settings(NEXT_FRAMEWORK=limits):
        port = MemoryPort()
        _, task = await _open(port, ticket)
        port.push_json({"type": "nope"})
        assert await _frame(port) == {"type": "error", "code": "unsupported"}
        port.push_json({"type": "pong"})
        port.push_json({"type": "nope"})
        port.push_json({"type": "pong"})
        port.push_json({"type": "nope"})
        assert await _frame(port) == {"type": "error", "code": "limit"}
        async with asyncio.timeout(5):
            await task
    assert port.close_code == Close.RATE_LIMITED


class _Routing(TopicSocket):
    async def handle(self, upstream: Upstream) -> bool:
        _SEEN.append((upstream.name, upstream.data, upstream.topic, False))
        return upstream.name == "mine"


@pytest.mark.django_db(transaction=True)
async def test_subclass_routes_events_through_handle(ticket: SocketTicket) -> None:
    _register()
    port = MemoryPort()
    _, task = await _open(port, ticket, socket_class=_Routing)
    port.push_json(_up("mine", 1, id="1"))
    first = await _frame(port)
    port.push_json(_up("typing", 2, id="2"))
    second = await _frame(port)
    await _close(port, task)
    assert [first, second] == [
        {"type": "ack", "id": "1", "ok": True},
        {"type": "ack", "id": "2", "ok": False, "error": "unknown"},
    ]
    assert _SEEN == [("mine", 1, "room:42", False), ("typing", 2, "room:42", False)]


@pytest.mark.django_db(transaction=True)
async def test_slow_handler_times_out_on_its_own_pool(ticket: SocketTicket) -> None:
    entered = threading.Event()
    release = threading.Event()
    threads: list[str] = []

    @on("room:{room}", "slow")
    def slow(upstream: Upstream) -> None:
        threads.append(threading.current_thread().name)
        entered.set()
        release.wait(5)

    limits = {"REALTIME": {"UPSTREAM": {"TIMEOUT": 30}, "HANDLER_POOL": {"SIZE": 8}}}
    with override_settings(NEXT_FRAMEWORK=limits):
        loop = asyncio.get_running_loop()
        clock = _LoopClock(loop)
        port = MemoryPort()
        with patch.object(loop, "time", clock):
            _, task = await _open(port, ticket)
            for index in range(3):
                port.push_json(_up("slow", id=str(index)))
            assert await asyncio.to_thread(entered.wait, 5)
            clock.offset += 31
            acks = [await _frame(port) for _ in range(3)]
            release.set()
            await until_loop(lambda: handler_pool.busy == 0)
            await _close(port, task)
    assert sorted(ack["id"] for ack in acks) == ["0", "1", "2"]
    assert {ack["error"] for ack in acks} == {"timeout"}
    assert threads
    assert all(name.startswith("next-handler") for name in threads)


_GATE: dict[str, asyncio.Event] = {}


@pytest.mark.django_db(transaction=True)
async def test_events_past_the_concurrency_are_refused_without_a_strike(
    ticket: SocketTicket,
) -> None:
    @on("room:{room}", "hold")
    async def hold(upstream: Upstream) -> None:
        await _GATE["open"].wait()

    limits = {"REALTIME": {"UPSTREAM": {"CONCURRENCY": 2}}}
    with override_settings(NEXT_FRAMEWORK=limits):
        _GATE["open"] = asyncio.Event()
        port = MemoryPort()
        _, task = await _open(port, ticket)
        port.push_json(_up("hold", id="1"))
        port.push_json(_up("hold", id="2"))
        for index in range(3, 7):
            port.push_json(_up("hold", id=str(index)))
        port.push_json(_up("hold"))
        refused = [await _frame(port) for _ in range(5)]
        _GATE["open"].set()
        held = [await _frame(port), await _frame(port)]
        port.push_json(_up("hold", id="8"))
        last = await _frame(port)
        await _close(port, task)
    assert refused == [
        *(
            {"type": "ack", "id": str(index), "ok": False, "error": "limit"}
            for index in range(3, 7)
        ),
        {"type": "error", "code": "limit"},
    ]
    assert sorted(frame["id"] for frame in held) == ["1", "2"]
    assert all(frame["ok"] for frame in held)
    assert last == {"type": "ack", "id": "8", "ok": True}
    assert port.close_code is None


@contextmanager
def _blocking() -> Generator[tuple[threading.Event, threading.Event]]:
    """Register a sync `block` handler that holds its thread until released."""
    entered = threading.Event()
    release = threading.Event()

    @on("room:{room}", "block")
    def block(upstream: Upstream) -> None:
        entered.set()
        release.wait(5)

    _register()
    try:
        yield entered, release
    finally:
        release.set()


def _ack(ack_id: str, error: str | None = None) -> dict[str, object]:
    if error is None:
        return {"type": "ack", "id": ack_id, "ok": True}
    return {"type": "ack", "id": ack_id, "ok": False, "error": error}


async def _open_pair(
    first: SocketTicket, second: SocketTicket
) -> tuple[MemoryPort, asyncio.Task[None], MemoryPort, asyncio.Task[None]]:
    port, other = MemoryPort(), MemoryPort()
    _, task = await _open(port, first)
    _, other_task = await _open(other, second)
    return port, task, other, other_task


_FAST = {"RATE": 1000, "BURST": 1000}


@pytest.mark.django_db(transaction=True)
async def test_a_timed_out_sync_handler_keeps_its_slot_until_it_returns(
    tickets: list[SocketTicket],
) -> None:
    limits = {
        "REALTIME": {
            "UPSTREAM": {"TIMEOUT": 30, "CONCURRENCY": 1, **_FAST},
            "HANDLER_POOL": {"SIZE": 8},
        }
    }
    with override_settings(NEXT_FRAMEWORK=limits), _blocking() as (entered, release):
        loop = asyncio.get_running_loop()
        clock = _LoopClock(loop)
        with patch.object(loop, "time", clock):
            port, task, other, other_task = await _open_pair(*tickets)
            port.push_json(_up("block", id="1"))
            assert await asyncio.to_thread(entered.wait, 5)
            clock.offset += 31
            assert await _frame(port) == _ack("1", "timeout")
            for index, name in enumerate(["cursor", "typing", "cursor"], start=2):
                port.push_json(_up(name, id=str(index)))
                assert await _frame(port) == _ack(str(index), "limit")
            other.push_json(_up("typing", id="1"))
            assert await _frame(other) == _ack("1")
            release.set()
            await until_loop(lambda: handler_pool.busy == 0)
            port.push_json(_up("cursor", id="5"))
            assert await _frame(port) == _ack("5")
            await _close(port, task)
            await _close(other, other_task)
        assert port.close_code is None


@pytest.mark.django_db(transaction=True)
async def test_one_connection_waits_for_its_share_while_another_runs(
    tickets: list[SocketTicket],
) -> None:
    limits = {"REALTIME": {"UPSTREAM": _FAST, "HANDLER_POOL": {"SIZE": 2}}}
    with (
        override_settings(NEXT_FRAMEWORK=limits),
        capture_signals(upstream_received, upstream_rejected) as recorder,
        _blocking() as (entered, release),
    ):
        port, task, other, other_task = await _open_pair(*tickets)
        port.push_json(_up("block", id="1"))
        assert await asyncio.to_thread(entered.wait, 5)
        port.push_json(_up("typing", id="2"))
        port.push_json(_up("cursor", id="3"))
        assert await _frame(port) == _ack("3")
        other.push_json(_up("typing", id="1"))
        assert await _frame(other) == _ack("1")
        release.set()
        acks = [await _frame(port), await _frame(port)]
        assert sorted(acks, key=lambda ack: ack["id"]) == [_ack("1"), _ack("2")]
        await _close(port, task)
        await _close(other, other_task)
        assert port.close_code is None
    assert _rejections(recorder) == []
    received = recorder.events_for(upstream_received)
    assert [event.kwargs["upstream"].name for event in received].count("typing") == 2


@pytest.mark.django_db(transaction=True)
async def test_a_full_pool_queues_sync_events_until_a_thread_frees(
    tickets: list[SocketTicket],
) -> None:
    limits = {"REALTIME": {"UPSTREAM": _FAST, "HANDLER_POOL": {"SIZE": 1}}}
    with (
        override_settings(NEXT_FRAMEWORK=limits),
        capture_signals(upstream_rejected) as recorder,
        _blocking() as (entered, release),
    ):
        port, task, other, other_task = await _open_pair(*tickets)
        port.push_json(_up("block", id="1"))
        assert await asyncio.to_thread(entered.wait, 5)
        other.push_json(_up("typing", id="1"))
        other.push_json(_up("cursor", id="2"))
        assert await _frame(other) == _ack("2")
        release.set()
        assert await _frame(port) == _ack("1")
        assert await _frame(other) == _ack("1")
        await _close(port, task)
        await _close(other, other_task)
        assert other.close_code is None
    assert _rejections(recorder) == []
    await until_loop(lambda: handler_pool.busy == 0)


@pytest.mark.django_db(transaction=True)
async def test_handler_never_sees_the_session_key_behind_the_subject(
    ticket: SocketTicket,
) -> None:
    received: list[Upstream] = []

    @on("room:{room}", "typing")
    def typing(upstream: Upstream) -> None:
        received.append(upstream)

    key = ticket.session.session_key
    assert key is not None
    port = MemoryPort()
    socket, task = await _open(port, ticket)
    port.push_json(_up("typing", id="1"))
    assert (await _frame(port))["ok"] is True
    await _close(port, task)
    (upstream,) = received
    values = [getattr(upstream, field.name) for field in fields(upstream)]
    assert all(key not in repr(value) for value in values)
    assert key not in repr(upstream)
    assert key not in repr(socket.handshake)
    assert upstream.subject == socket.handshake.subject
    assert len(upstream.subject) == 64


def _rejections(recorder: SignalRecorder) -> list[str]:
    return [event.kwargs["reason"] for event in recorder.events_for(upstream_rejected)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("frame", "reason"),
    [
        (_up("typing", topic="room:7", id="1"), "topic"),
        (_up("nobody", id="1"), "unknown"),
        (_up("boom", id="1"), "internal"),
        (_up("typing", "x" * 20000, id="1"), "too_big"),
    ],
)
async def test_rejected_event_is_reported_before_its_ack(
    frame: dict[str, object], reason: str, ticket: SocketTicket
) -> None:
    _register()
    with capture_signals(upstream_rejected) as recorder:
        port = MemoryPort()
        socket, task = await _open(port, ticket)
        port.push_json(frame)
        ack = await _frame(port)
        assert ack["error"] == reason
        assert _rejections(recorder) == [reason]
        await _close(port, task)
    (event,) = recorder.events_for(upstream_rejected)
    assert event.sender is TopicSocket
    assert event.kwargs == {
        "topic": frame["topic"],
        "name": frame["name"],
        "reason": reason,
        "connection": socket.connection_id,
        "subject": socket.handshake.subject,
    }


@pytest.mark.django_db(transaction=True)
async def test_delivered_event_is_never_reported_as_rejected(
    ticket: SocketTicket,
) -> None:
    _register()
    with capture_signals(upstream_rejected) as recorder:
        port = MemoryPort()
        _, task = await _open(port, ticket)
        port.push_json(_up("typing", id="1"))
        assert (await _frame(port))["ok"] is True
        await _close(port, task)
    assert len(recorder) == 0


@pytest.mark.django_db(transaction=True)
async def test_denied_event_is_reported_before_the_close(ticket: SocketTicket) -> None:
    _register()
    with capture_signals(upstream_rejected) as recorder:
        port = MemoryPort()
        _, task = await _open(port, ticket, recheck=True)
        _GRANTS["room"] = False
        port.push_json(_up("typing"))
        async with asyncio.timeout(5):
            await task
    assert _rejections(recorder) == ["denied"]


@pytest.mark.django_db(transaction=True)
async def test_refused_events_are_reported_as_limit_with_or_without_an_id(
    ticket: SocketTicket,
) -> None:
    _register()
    with (
        override_settings(NEXT_FRAMEWORK=_TIGHT),
        capture_signals(upstream_rejected) as recorder,
    ):
        port = MemoryPort()
        _, task = await _open(port, ticket)
        for frame in (
            _up("typing", id="1"),
            _up("typing", id="2"),
            _up("typing", id="3"),
            _up("typing"),
            _up("typing", id="5"),
        ):
            port.push_json(frame)
        async with asyncio.timeout(5):
            await task
    assert _rejections(recorder) == ["limit", "limit", "limit"]


@pytest.mark.django_db(transaction=True)
async def test_event_past_the_concurrency_is_reported_as_limit(
    ticket: SocketTicket,
) -> None:
    @on("room:{room}", "hold")
    async def hold(upstream: Upstream) -> None:
        await _GATE["open"].wait()

    limits = {"REALTIME": {"UPSTREAM": {"CONCURRENCY": 1}}}
    with (
        override_settings(NEXT_FRAMEWORK=limits),
        capture_signals(upstream_rejected) as recorder,
    ):
        _GATE["open"] = asyncio.Event()
        port = MemoryPort()
        _, task = await _open(port, ticket)
        port.push_json(_up("hold", id="1"))
        port.push_json(_up("hold", id="2"))
        assert (await _frame(port))["error"] == "limit"
        _GATE["open"].set()
        assert (await _frame(port))["ok"] is True
        await _close(port, task)
    assert _rejections(recorder) == ["limit"]


class _LoopClock:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._real = loop.time
        self.offset = 0.0

    def __call__(self) -> float:
        return self._real() + self.offset


@pytest.mark.django_db(transaction=True)
async def test_timed_out_event_is_reported_as_timeout(ticket: SocketTicket) -> None:
    @on("room:{room}", "stall")
    async def stall(upstream: Upstream) -> None:
        _GATE["started"].set()
        await _GATE["open"].wait()

    limits = {"REALTIME": {"UPSTREAM": {"TIMEOUT": 30}}}
    with (
        override_settings(NEXT_FRAMEWORK=limits),
        capture_signals(upstream_rejected) as recorder,
    ):
        _GATE["started"], _GATE["open"] = asyncio.Event(), asyncio.Event()
        loop = asyncio.get_running_loop()
        clock = _LoopClock(loop)
        port = MemoryPort()
        with patch.object(loop, "time", clock):
            _, task = await _open(port, ticket)
            port.push_json(_up("stall", id="1"))
            await _GATE["started"].wait()
            clock.offset += 31
            assert (await _frame(port))["error"] == "timeout"
            await _close(port, task)
    assert _rejections(recorder) == ["timeout"]


@pytest.mark.django_db(transaction=True)
async def test_slow_rejected_receiver_never_stalls_the_reads(
    ticket: SocketTicket,
) -> None:
    _register()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow(**kwargs: object) -> None:
        entered.set()
        await release.wait()

    limits = {"REALTIME": {"UPSTREAM": {"RATE": 0.001, "BURST": 1}}}
    upstream_rejected.connect(slow, weak=False)
    try:
        with (
            override_settings(NEXT_FRAMEWORK=limits),
            capture_signals(upstream_rejected) as recorder,
        ):
            port = MemoryPort()
            _, task = await _open(port, ticket)
            port.push_json(_up("typing", id="1"))
            port.push_json(_up("typing", id="2"))
            received = [await _frame(port), await _frame(port)]
            await entered.wait()
            port.push_json({"type": "pong"})
            port.push_json({"type": "pong"})
            received.append(await _frame(port))
            assert not task.done()
            release.set()
            async with asyncio.timeout(5):
                await task
            assert port.close_code == Close.RATE_LIMITED
    finally:
        upstream_rejected.disconnect(slow)
    assert sorted(received, key=lambda frame: str(frame.get("id"))) == [
        {"type": "ack", "id": "1", "ok": True},
        {"type": "ack", "id": "2", "ok": False, "error": "limit"},
        {"type": "error", "code": "limit"},
    ]
    assert _rejections(recorder) == ["limit"]


def _broken_receiver(**kwargs: object) -> None:
    msg = "receiver failed"
    raise ValueError(msg)


@contextmanager
def _failing(*signals: Signal) -> Generator[None]:
    for signal in signals:
        signal.connect(_broken_receiver, weak=False)
    try:
        yield
    finally:
        for signal in signals:
            signal.disconnect(_broken_receiver)


@pytest.mark.django_db(transaction=True)
async def test_failing_receivers_leave_the_acks_as_they_were(
    caplog: pytest.LogCaptureFixture, ticket: SocketTicket
) -> None:
    _register()
    with (
        _failing(upstream_received, upstream_rejected),
        caplog.at_level("ERROR", "next.realtime.signals"),
    ):
        port = MemoryPort()
        _, task = await _open(port, ticket)
        port.push_json(_up("typing", 1, id="1"))
        first = await _frame(port)
        port.push_json(_up("nobody", id="2"))
        second = await _frame(port)
        await _close(port, task)
    assert [first, second] == [
        {"type": "ack", "id": "1", "ok": True},
        {"type": "ack", "id": "2", "ok": False, "error": "unknown"},
    ]
    assert [entry[1] for entry in _SEEN] == [1]
    logged = [
        record.getMessage()
        for record in caplog.records
        if record.name == "next.realtime.signals"
    ]
    assert len(logged) == 2
    assert "upstream_received" in logged[0]
    assert "upstream_rejected" in logged[1]
    assert "topic room:42" in logged[1]


@pytest.mark.django_db(transaction=True)
async def test_timeout_raised_inside_the_handler_is_internal_not_timeout(
    ticket: SocketTicket,
) -> None:
    @on("room:{room}", "raises")
    async def raises(upstream: Upstream) -> None:
        raise TimeoutError

    with capture_signals(upstream_rejected) as recorder:
        port = MemoryPort()
        _, task = await _open(port, ticket)
        port.push_json(_up("raises", id="1"))
        ack = await _frame(port)
        await _close(port, task)
    assert ack == {"type": "ack", "id": "1", "ok": False, "error": "internal"}
    assert _rejections(recorder) == ["internal"]


@pytest.fixture()
def writer(transactional_db: None) -> tuple[AbstractBaseUser, SocketTicket]:
    user, session = signed_in_session("writer", "view_user")
    return user, issue_session_ticket(authorizer_ref=_AUTHORIZER, session=session)


@pytest.mark.django_db(transaction=True)
async def test_handler_sees_the_user_the_last_recheck_loaded(
    clock: ServerClock, writer: tuple[AbstractBaseUser, SocketTicket]
) -> None:
    user, ticket = writer
    allowed: list[bool] = []

    @on("room:{room}", "perm")
    def perm(upstream: Upstream) -> None:
        allowed.append(upstream.user.has_perm("auth.view_user"))

    with patch.object(
        socket_module, "SocketAccessCheck", partial(SocketAccessCheck, clock=clock)
    ):
        port = MemoryPort()
        handshake = Handshake(ticket.credential, user, None)
        socket = TopicSocket(port, handshake, broker=MemoryBroker(), heartbeat=60)
        task = asyncio.create_task(socket.serve(port.inbound()))
        port.push_json(ticket.subscribe_frame())
        assert (await _frame(port))["type"] == "hello"
        port.push_json(_up("perm", id="1"))
        assert (await _frame(port))["ok"] is True
        await sync_to_async(user.user_permissions.clear)()
        port.push_json(_up("perm", id="2"))
        assert (await _frame(port))["ok"] is True
        clock.now = 60
        port.push_json(_up("perm", id="3"))
        assert (await _frame(port))["ok"] is True
        await _close(port, task)
    assert allowed == [True, True, False]
