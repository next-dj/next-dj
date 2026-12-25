import asyncio
import json
import logging
import math

import pytest
from django.contrib.auth.models import AnonymousUser

from next.realtime import WebSocketApp, outbox as outbox_module, socket as socket_module
from next.realtime.attendance import Attendance
from next.realtime.backends import BrokerBackend, MemoryBroker
from next.realtime.frames import Close
from next.realtime.manager import broker_manager
from next.realtime.messages import Message
from next.realtime.roster import EVENT
from next.realtime.socket import Handshake, TopicSocket
from next.testing.realtime import (
    MemoryPort,
    SocketTicket,
    WebSocketCommunicator,
    override_websocket_mount,
)
from tests.support.realtime import (
    LiveStreams,
    PlainBroker,
    ScriptedBroker,
    ServerClock,
    issue_session_ticket,
    manual_schedule,
    refresh_envelope,
    signed_in_session,
)
from tests.support.waits import until_loop


_HERE = "tests.realtime.test_socket_presence"
_TOPIC = "room:42"
_IDENTIFY = f"{_HERE}.identify_guest"
_VISITOR = f"{_HERE}.identify_visitor"

pytestmark = pytest.mark.django_db(transaction=True)


def identify_guest(user: object, topic: str) -> dict[str, object]:
    name = getattr(user, "username", "") or "guest"
    return {"name": name, "topic": topic}


def identify_visitor(user: object, topic: str, subject: str) -> dict[str, object]:
    return {"name": f"Guest {subject[:4]}"}


def _broker() -> MemoryBroker:
    return MemoryBroker(schedule=manual_schedule)


def _socket(
    port: MemoryPort,
    ticket: SocketTicket,
    broker: BrokerBackend,
    *,
    heartbeat: float = 60,
) -> TopicSocket:
    handshake = Handshake(ticket.credential, AnonymousUser(), None)
    return TopicSocket(port, handshake, broker=broker, heartbeat=heartbeat)


async def _frame(port: MemoryPort) -> dict[str, object]:
    async with asyncio.timeout(5):
        return await port.receive_json()


async def _finish(task: asyncio.Task[None]) -> None:
    async with asyncio.timeout(5):
        await task


async def _open(
    port: MemoryPort, ticket: SocketTicket, broker: BrokerBackend
) -> tuple[TopicSocket, asyncio.Task[None], dict[str, object]]:
    socket = _socket(port, ticket, broker)
    task = asyncio.create_task(socket.serve(port.inbound()))
    port.push_json(ticket.subscribe_frame())
    hello = await _frame(port)
    assert hello["type"] == "hello"
    return socket, task, hello


def _presence_detail(frame: dict[str, object]) -> object:
    assert frame["type"] == "patches"
    (op,) = frame["data"]["ops"]
    assert op["op"] == "event"
    assert op["name"] == EVENT
    return op["detail"]


@pytest.fixture()
def presence_ticket(transactional_db: None) -> SocketTicket:
    return issue_session_ticket(presence=True)


@pytest.fixture()
def identify_ticket(transactional_db: None) -> SocketTicket:
    return issue_session_ticket(presence=_IDENTIFY)


@pytest.fixture()
def visitor_ticket(transactional_db: None) -> SocketTicket:
    return issue_session_ticket(presence=_VISITOR)


@pytest.fixture()
def visitor_tickets(transactional_db: None) -> list[SocketTicket]:
    return [issue_session_ticket(presence=_VISITOR) for _ in range(2)]


async def test_ticket_presence_joins_before_hello_under_the_connection_id(
    identify_ticket: SocketTicket,
) -> None:
    broker = _broker()
    port = MemoryPort()
    socket, task, _ = await _open(port, identify_ticket, broker)
    assert broker.presence(_TOPIC).count == 1
    assert broker.presence(_TOPIC).members == ({"name": "guest", "topic": _TOPIC},)
    assert set(broker._rosters[_TOPIC].identified) == {socket.connection_id}
    port.disconnect()
    await _finish(task)
    assert broker.presence(_TOPIC).count == 0


async def test_identify_taking_the_subject_names_an_anonymous_member(
    visitor_ticket: SocketTicket,
) -> None:
    broker = _broker()
    port = MemoryPort()
    socket, task, _ = await _open(port, visitor_ticket, broker)
    subject = socket.handshake.subject
    assert subject
    assert broker.presence(_TOPIC).members == ({"name": f"Guest {subject[:4]}"},)
    port.disconnect()
    await _finish(task)


async def test_two_visitors_are_two_members_under_their_own_subjects(
    visitor_tickets: list[SocketTicket],
) -> None:
    broker = _broker()
    ports = [MemoryPort() for _ in visitor_tickets]
    opened = [
        await _open(port, ticket, broker)
        for port, ticket in zip(ports, visitor_tickets, strict=True)
    ]
    names = {f"Guest {socket.handshake.subject[:4]}" for socket, _, _ in opened}
    assert len({socket.handshake.subject for socket, _, _ in opened}) == 2
    members = broker.presence(_TOPIC).members
    # Two subjects of one short name are one member, which happens once in 65536 runs.
    assert len(members) == len(names)
    assert {member["name"] for member in members} == names
    for port, (_, task, _) in zip(ports, opened, strict=True):
        port.disconnect()
        await _finish(task)


@pytest.fixture()
def presence_pair(
    transactional_db: None, *, presence: bool | str
) -> list[SocketTicket]:
    return [issue_session_ticket(presence=presence) for _ in range(2)]


@pytest.mark.parametrize(
    ("presence", "detail"),
    [
        (True, {"count": 2}),
        (_IDENTIFY, {"count": 1, "members": [{"name": "guest", "topic": _TOPIC}]}),
    ],
    ids=["count", "members"],
)
async def test_snapshot_reaches_the_other_subscriber_past_its_hello(
    detail: dict[str, object], presence_pair: list[SocketTicket]
) -> None:
    first, second = presence_pair
    broker = _broker()
    early, late = MemoryPort(), MemoryPort()
    _, early_task, _ = await _open(early, first, broker)
    assert _presence_detail(await _frame(early))["count"] == 1
    _, late_task, _ = await _open(late, second, broker)
    assert _presence_detail(await _frame(late)) == detail
    assert broker.presence_schedule.run_due(math.inf) == 1
    frame = await _frame(early)
    assert _presence_detail(frame) == detail
    assert {"seq", "epoch"}.isdisjoint(frame["data"])
    assert frame["data"]["topic"] == _TOPIC
    assert broker.positions([_TOPIC])[_TOPIC].seq == 0
    for port, task in ((early, early_task), (late, late_task)):
        port.disconnect()
        await _finish(task)


async def test_ticket_without_presence_stays_out_of_the_roster(
    session_ticket: SocketTicket,
) -> None:
    broker = _broker()
    port = MemoryPort()
    _, task, _ = await _open(port, session_ticket, broker)
    assert broker.presence(_TOPIC).count == 0
    assert broker.presence_schedule.pending() == ()
    port.disconnect()
    await _finish(task)


async def test_cancelling_serve_leaves_the_roster(
    presence_ticket: SocketTicket,
) -> None:
    broker = _broker()
    port = MemoryPort()
    _, task, _ = await _open(port, presence_ticket, broker)
    assert broker.presence(_TOPIC).count == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert broker.presence(_TOPIC).count == 0


async def test_a_failing_stream_leaves_the_roster(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    presence_ticket: SocketTicket,
) -> None:
    def failing_patches(message: Message, *args: object, **kwargs: object) -> str:
        msg = "encoding failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(outbox_module, "shared_patches", failing_patches)
    broker = _broker()
    port = MemoryPort()
    _, task, _ = await _open(port, presence_ticket, broker)
    await broker.apublish(_TOPIC, refresh_envelope())
    await _finish(task)
    assert port.close_code == Close.INTERNAL
    assert broker.presence(_TOPIC).count == 0
    assert "Realtime WebSocket stream failed" in caplog.text


class StalledPort(MemoryPort):
    """A memory port whose peer never reads, so every send blocks."""

    def __init__(self) -> None:
        """Start with no send attempted."""
        super().__init__()
        self.entered = asyncio.Event()

    async def send(self, text: str) -> None:
        self.entered.set()
        await asyncio.Event().wait()


class _Joining(Attendance):
    """Tell the test once the join of the record landed."""

    def __init__(self, broker, members, *, joined: asyncio.Event, **options) -> None:
        """Keep the event the join sets."""
        super().__init__(broker, members, **options)
        self.joined = joined

    async def ajoin(self) -> None:
        await super().ajoin()
        self.joined.set()


class _PatientSocket(TopicSocket):
    def __init__(self, *args, joined: asyncio.Event, **kwargs) -> None:
        """Hand the join event to the attendance it builds."""
        super().__init__(*args, **kwargs)
        self.joined = joined

    async def attend(self, broker, claims):
        return _Joining(
            broker,
            dict.fromkeys(claims.topics),
            heartbeat=self._heartbeat,
            connection=self.connection_id,
            joined=self.joined,
        )


async def test_watchdog_drop_leaves_the_roster(
    caplog: pytest.LogCaptureFixture, clock: ServerClock, presence_ticket: SocketTicket
) -> None:
    caplog.set_level(logging.INFO, logger=socket_module.__name__)
    broker = _broker()
    port = StalledPort()
    handshake = Handshake(presence_ticket.credential, AnonymousUser(), None)
    joined = asyncio.Event()
    socket = _PatientSocket(port, handshake, broker=broker, heartbeat=1, joined=joined)
    task = asyncio.create_task(socket.serve(port.inbound()))
    port.push_json(presence_ticket.subscribe_frame())
    async with asyncio.timeout(5):
        await joined.wait()
        await port.entered.wait()
    assert broker.presence(_TOPIC).count == 1
    clock.advance(2)
    await _finish(task)
    assert port.close_code is None
    assert broker.presence(_TOPIC).count == 0
    assert "dropped a client that stopped reading" in caplog.text


_HEARTBEAT = 10
_SOCKET_WAITS = 3


async def _elapse(clock: ServerClock, seconds: float) -> None:
    """Advance once the watch, the upkeep and the subscription all wait again."""
    await until_loop(lambda: len(clock.armed) == _SOCKET_WAITS)
    clock.advance(seconds)


async def _ping(port: MemoryPort) -> None:
    async with asyncio.timeout(5):
        while (await port.receive_json())["type"] != "ping":
            pass


async def _pong(port: MemoryPort, socket: TopicSocket) -> None:
    port.push_json({"type": "pong"})
    await until_loop(lambda: socket._pinged_at is None)


def _patched(port: MemoryPort) -> int:
    return sum(json.loads(text)["type"] == "patches" for text in port.sent)


async def _trickle(
    clock: ServerClock, port: MemoryPort, broker: BrokerBackend, count: int
) -> None:
    """Deliver a message every half heartbeat, so the subscription is never idle."""
    for _ in range(count):
        await _elapse(clock, _HEARTBEAT / 2)
        before = _patched(port)
        await broker.apublish(_TOPIC, refresh_envelope())
        await until_loop(lambda before=before: _patched(port) == before + 1)


async def test_peer_silent_two_heartbeats_past_a_ping_is_dropped_from_the_roster(
    caplog: pytest.LogCaptureFixture, clock: ServerClock, presence_ticket: SocketTicket
) -> None:
    caplog.set_level(logging.INFO, logger=socket_module.__name__)
    broker = _broker()
    port = MemoryPort()
    socket = _socket(port, presence_ticket, broker, heartbeat=_HEARTBEAT)
    task = asyncio.create_task(socket.serve(port.inbound()))
    port.push_json(presence_ticket.subscribe_frame())
    await _elapse(clock, _HEARTBEAT)
    await _ping(port)
    await _elapse(clock, _HEARTBEAT)
    await _elapse(clock, _HEARTBEAT)
    await _elapse(clock, _HEARTBEAT / 2)
    assert not task.done()
    assert broker.presence(_TOPIC).count == 1
    clock.advance(_HEARTBEAT / 2)
    await _finish(task)
    assert port.close_code is None
    assert broker.presence(_TOPIC).count == 0
    assert "dropped a client that stopped answering" in caplog.text


async def test_peer_answering_every_ping_stays_in_the_roster(
    clock: ServerClock, presence_ticket: SocketTicket
) -> None:
    broker = _broker()
    port = MemoryPort()
    socket = _socket(port, presence_ticket, broker, heartbeat=_HEARTBEAT)
    task = asyncio.create_task(socket.serve(port.inbound()))
    port.push_json(presence_ticket.subscribe_frame())
    for _ in range(6):
        await _elapse(clock, _HEARTBEAT)
        await _ping(port)
        await _pong(port, socket)
    assert not task.done()
    assert broker.presence(_TOPIC).count == 1
    port.disconnect()
    await _finish(task)


async def test_silent_peer_on_a_trickling_topic_is_pinged_and_dropped(
    caplog: pytest.LogCaptureFixture, clock: ServerClock, presence_ticket: SocketTicket
) -> None:
    caplog.set_level(logging.INFO, logger=socket_module.__name__)
    broker = _broker()
    port = MemoryPort()
    socket = _socket(port, presence_ticket, broker, heartbeat=_HEARTBEAT)
    task = asyncio.create_task(socket.serve(port.inbound()))
    port.push_json(presence_ticket.subscribe_frame())
    await _trickle(clock, port, broker, 4)
    await _ping(port)
    await _trickle(clock, port, broker, 5)
    assert not task.done()
    await _elapse(clock, _HEARTBEAT / 2)
    await _finish(task)
    assert port.close_code is None
    assert broker.presence(_TOPIC).count == 0
    assert "dropped a client that stopped answering" in caplog.text


async def test_ponging_peer_on_a_trickling_topic_stays(
    clock: ServerClock, presence_ticket: SocketTicket
) -> None:
    broker = _broker()
    port = MemoryPort()
    socket = _socket(port, presence_ticket, broker, heartbeat=_HEARTBEAT)
    task = asyncio.create_task(socket.serve(port.inbound()))
    port.push_json(presence_ticket.subscribe_frame())
    for _ in range(4):
        await _trickle(clock, port, broker, 4)
        await _ping(port)
        await _pong(port, socket)
    assert not task.done()
    assert broker.presence(_TOPIC).count == 1
    port.disconnect()
    await _finish(task)


async def test_the_upkeep_timer_touches_the_record_without_a_frame(
    clock: ServerClock, presence_ticket: SocketTicket
) -> None:
    broker = ScriptedBroker(schedule=manual_schedule)
    port = MemoryPort()
    socket = _socket(port, presence_ticket, broker, heartbeat=_HEARTBEAT)
    task = asyncio.create_task(socket.serve(port.inbound()))
    port.push_json(presence_ticket.subscribe_frame())
    assert (await _frame(port))["type"] == "hello"
    (record,) = broker._rosters[_TOPIC].anonymous.values()
    assert _presence_detail(await _frame(port)) == {"count": 1}
    clock.advance(_HEARTBEAT)
    await until_loop(
        lambda: (
            broker._rosters[_TOPIC].anonymous[socket.connection_id]
            == record + _HEARTBEAT
        )
    )
    assert json.loads(port.sent[-1])["type"] != "ping"
    port.disconnect()
    await _finish(task)


async def test_presence_on_a_broker_without_it_closes_internal(
    caplog: pytest.LogCaptureFixture,
    streams: LiveStreams,
    presence_ticket: SocketTicket,
) -> None:
    broker = PlainBroker()
    port = MemoryPort()
    socket = _socket(port, presence_ticket, broker)
    port.push_json(presence_ticket.subscribe_frame())
    await _finish(asyncio.create_task(socket.serve(port.inbound())))
    assert port.sent == []
    assert port.close_code == Close.INTERNAL
    assert streams.live(of=socket) == 0
    assert "keeps no presence" in caplog.text


@pytest.fixture()
def referenced_ticket(reference: str, transactional_db: None) -> SocketTicket:
    return issue_session_ticket(presence=reference)


@pytest.mark.parametrize(
    "reference", [f"{_HERE}.missing", f"{_HERE}._TOPIC"], ids=["missing", "constant"]
)
async def test_unusable_identify_reference_closes_with_auth_error(
    referenced_ticket: SocketTicket,
) -> None:
    broker = _broker()
    port = MemoryPort()
    socket = _socket(port, referenced_ticket, broker)
    port.push_json(referenced_ticket.subscribe_frame())
    await _finish(asyncio.create_task(socket.serve(port.inbound())))
    assert port.close_code == Close.SESSION
    assert broker.presence(_TOPIC).count == 0


@pytest.fixture()
def ada_ticket(transactional_db: None) -> SocketTicket:
    _user, session = signed_in_session("ada")
    return issue_session_ticket(presence=_IDENTIFY, session=session)


async def test_app_identifies_the_session_user_by_the_ticket_reference(
    monkeypatch: pytest.MonkeyPatch, ada_ticket: SocketTicket
) -> None:
    broker = _broker()
    monkeypatch.setattr(broker_manager, "_backend", broker)
    with override_websocket_mount():
        communicator = WebSocketCommunicator(
            WebSocketApp(),
            "/_next/ws/",
            headers=[
                (b"host", b"testserver"),
                (b"origin", b"http://testserver"),
                ada_ticket.cookie,
            ],
        )
        assert (await communicator.connect())[0]
        await communicator.send_json_to(ada_ticket.subscribe_frame())
        assert (await communicator.receive_json_from())["type"] == "hello"
        assert broker.presence(_TOPIC).members == ({"name": "ada", "topic": _TOPIC},)
        await communicator.disconnect()
    assert broker.presence(_TOPIC).count == 0


class _SilentSocket(TopicSocket):
    async def attend(self, broker, claims):
        return None


async def test_socket_attend_hook_can_keep_a_ticket_out_of_the_roster(
    presence_ticket: SocketTicket,
) -> None:
    broker = _broker()
    port = MemoryPort()
    handshake = Handshake(presence_ticket.credential, AnonymousUser(), None)
    socket = _SilentSocket(port, handshake, broker=broker, heartbeat=60)
    task = asyncio.create_task(socket.serve(port.inbound()))
    port.push_json(presence_ticket.subscribe_frame())
    assert (await _frame(port))["type"] == "hello"
    assert broker.presence(_TOPIC).count == 0
    port.disconnect()
    await _finish(task)
