import asyncio
import itertools
import json
import math
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager, contextmanager, nullcontext
from functools import partial
from types import SimpleNamespace
from unittest.mock import create_autospec

import pytest
from asgiref.sync import ThreadSensitiveContext, sync_to_async
from django.contrib.auth import (
    BACKEND_SESSION_KEY,
    HASH_SESSION_KEY,
    SESSION_KEY,
    get_user_model,
)
from django.contrib.auth.middleware import AuthenticationMiddleware
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core.exceptions import ImproperlyConfigured
from django.core.handlers.asgi import ASGIRequest
from django.db import connections
from django.http import JsonResponse
from django.http.response import HttpResponseBase
from django.test import (
    AsyncClient,
    AsyncRequestFactory,
    RequestFactory,
    override_settings,
)
from django.urls import path
from django.utils.functional import SimpleLazyObject

from next.identity import SessionView
from next.partial import Patches
from next.partial.envelope import Envelope
from next.partial.signals import sse_stream_closed
from next.partial.stream import StreamEnd, StreamHello, StreamRetry
from next.realtime import (
    MemoryBroker,
    TopicStream,
    WebSocketApp,
    apublish,
    negotiation,
    publish,
    transports,
)
from next.realtime.attendance import Attendance
from next.realtime.backends import BrokerBackend
from next.realtime.errors import BrokerConnectionError, InvalidTicketError
from next.realtime.manager import broker_manager
from next.realtime.messages import Message, Position
from next.realtime.signals import stream_subscribed, stream_unsubscribed
from next.realtime.tickets import verify_ticket
from next.testing import (
    SseEvent,
    SseReader,
    capture_signals,
    of_connection,
    of_request,
    override_next_settings,
)
from next.testing.realtime import WebSocketCommunicator, override_websocket_mount
from tests.support.logs import messages
from tests.support.realtime import (
    LiveStreams,
    ServerClock,
    anext_item,
    published,
    signed_in_session,
)
from tests.support.sse import StalledSend, serve_stream
from tests.support.waits import WAIT, until_loop


def _suppress_message(message):
    return None


def _event_transform(message):
    return Patches(None).event("poll:update", {"seq": message.seq})


def _allow_topic(_user: object, _topic: str) -> bool:
    return True


def _name_guest(_user: object, _topic: str) -> dict[str, object]:
    return {"name": "guest"}


@pytest.fixture()
def ws_available():
    with override_websocket_mount(mounted=True):
        yield


def _negotiate(request, *topics: str, **options: object) -> HttpResponseBase:
    return TopicStream(request, *topics, **options).render()


def _body(response: JsonResponse) -> dict[str, object]:
    assert isinstance(response, JsonResponse)
    assert response["Content-Type"] == "application/json"
    return json.loads(response.content)


def test_sync_topic_stream_published_message_follows_retry_and_hello(
    memory_broker: MemoryBroker, streams: LiveStreams
) -> None:
    request = RequestFactory().get("/polls/1/stream/")
    stream = TopicStream(
        request, "poll:1", heartbeat_seconds=0.01, server_clock=lambda: 12.345
    )
    with SseReader(stream) as events:
        hello = next(events)
        assert events.retry is not None
        publish("poll:1", Patches(None).refresh(zone="results"), on_commit=False)
        frame = next(events)

    assert hello.event == "next-hello"
    assert hello.json()["protocol"] == 2
    assert hello.json()["topics"] == {"poll:1": {"epoch": "", "seq": 0}}
    epoch = memory_broker.positions(["poll:1"])["poll:1"].epoch
    assert (frame.id, frame.event) == (f"{epoch}:1", "next-patches")
    assert '"zone":"results"' in frame.data
    assert frame.json()["topic"] == "poll:1"
    assert frame.json()["seq"] == 1
    assert frame.json()["epoch"] == epoch
    assert frame.json()["server_time"] == 12345
    assert streams.live(of=stream) == 0


def test_sync_topic_stream_idle_emits_heartbeats_after_hello(
    memory_broker: MemoryBroker, streams: LiveStreams
) -> None:
    stream = TopicStream(RequestFactory().get("/"), "poll:1", heartbeat_seconds=0.01)
    with SseReader(stream):
        iterator = stream.streaming_content
        assert next(iterator).startswith(b"retry: ")
        assert next(iterator).startswith(b"event: next-hello")
        assert next(iterator) == _HEARTBEAT
        assert next(iterator) == _HEARTBEAT
    assert streams.live(of=stream) == 0


def test_sync_topic_stream_holds_no_connection_after_a_recheck(
    memory_broker: MemoryBroker, file_alias: str
) -> None:
    asked: list[bool] = []

    def authorize(_user: object, _topic: str) -> bool:
        asked.append(Session.objects.using(file_alias).exists())
        return True

    stream = TopicStream(
        RequestFactory().get("/"),
        "poll:1",
        authorize=authorize,
        heartbeat_seconds=0.001,
    )
    with SseReader(stream):
        frames = stream.streaming_content
        assert next(frames) == b"retry: 3000\n\n"
        for frame in itertools.islice(frames, 4):
            assert connections[file_alias].connection is None, frame
    assert len(asked) >= 2


@pytest.fixture()
def querying(file_alias: str) -> SimpleNamespace:
    """Return callables of a stream that query the file database, their runs counted."""
    asked: list[bool] = []

    def identify(_user: object, _topic: str) -> dict[str, object]:
        asked.append(Session.objects.using(file_alias).exists())
        return {"name": "guest"}

    def transform(message: Message) -> Envelope:
        asked.append(Session.objects.using(file_alias).exists())
        return message.envelope

    async def atransform(message: Message) -> Envelope:
        asked.append(await Session.objects.using(file_alias).aexists())
        return message.envelope

    return SimpleNamespace(
        alias=file_alias,
        asked=asked,
        held=lambda: connections[file_alias].connection is not None,
        options={
            "identify": {"presence": identify},
            "transform": {"transform": transform},
            "atransform": {"transform": atransform},
        },
    )


@pytest.mark.parametrize("option", ["identify", "transform", "atransform"])
def test_sync_topic_stream_waits_without_the_connection_of_a_callable(
    memory_broker: MemoryBroker, querying: SimpleNamespace, option: str
) -> None:
    published(memory_broker, 2, "poll:1")
    epoch = memory_broker.positions(["poll:1"])["poll:1"].epoch
    stream = TopicStream(
        RequestFactory().get("/", headers={"Last-Event-ID": f"{epoch}:1"}),
        "poll:1",
        heartbeat_seconds=WAIT,
        **querying.options[option],
    )
    with SseReader(stream):
        frames = stream.streaming_content
        while b"next-hello" not in next(frames):
            pass
        assert (len(querying.asked), querying.held()) == (1, False)
        publish("poll:1", Patches(None).refresh(zone="results"), on_commit=False)
        while b"next-patches" not in next(frames):
            assert not querying.held()
        assert not querying.held()
    assert len(querying.asked) == (1 if option == "identify" else 2)


async def test_async_topic_stream_waits_without_the_connection_of_a_transform(
    memory_broker: MemoryBroker, querying: SimpleNamespace
) -> None:
    published(memory_broker, 2, "poll:1")
    epoch = memory_broker.positions(["poll:1"])["poll:1"].epoch
    stream = TopicStream(
        AsyncRequestFactory().get("/", headers={"Last-Event-ID": f"{epoch}:1"}),
        "poll:1",
        heartbeat_seconds=WAIT,
        **querying.options["atransform"],
    )
    held = sync_to_async(querying.held)
    async with ThreadSensitiveContext():
        assert await Session.objects.using(querying.alias).acount() == 0
        assert await held()
        frames = aiter(stream)
        while b"next-hello" not in await anext(frames):
            pass
        assert (len(querying.asked), await held()) == (1, False)
        await apublish("poll:1", Patches(None).refresh(zone="results"))
        while b"next-patches" not in await anext(frames):
            assert not await held()
        assert (len(querying.asked), await held()) == (2, False)
        await frames.aclose()


async def test_async_topic_stream_waits_without_the_connection_of_a_hook(
    memory_broker: MemoryBroker, querying: SimpleNamespace
) -> None:
    class Hooked(TopicStream):
        async def aattend(self, backend: BrokerBackend) -> Attendance | None:
            querying.asked.append(await Session.objects.using(querying.alias).aexists())
            return await super().aattend(backend)

    stream = Hooked(AsyncRequestFactory().get("/"), "poll:1", heartbeat_seconds=WAIT)
    async with ThreadSensitiveContext():
        frames = aiter(stream)
        while b"next-hello" not in await anext(frames):
            pass
        assert querying.asked == [False]
        assert not await sync_to_async(querying.held)()
        await frames.aclose()


@pytest.mark.parametrize("within", [ThreadSensitiveContext, nullcontext])
async def test_no_topic_stream_takes_the_connection_a_transform_of_another_reads(
    memory_broker: MemoryBroker, file_alias: str, within: type
) -> None:
    kept = [
        Session(session_key=f"k{row}", expire_date="2030-01-01T00:00:00Z")
        for row in range(6)
    ]
    await Session.objects.using(file_alias).abulk_create(kept)
    reading, ended = asyncio.Event(), asyncio.Event()
    rows: list[str] = []

    async def long(message: Message) -> Envelope:
        sessions = Session.objects.using(file_alias)
        async for row in sessions.aiterator(chunk_size=2):
            rows.append(row.session_key)
            reading.set()
            await ended.wait()
        return message.envelope

    async def short(message: Message) -> Envelope:
        await Session.objects.using(file_alias).aexists()
        return message.envelope

    async def served(topic: str, transform: Callable[[Message], object]) -> bytes:
        stream = TopicStream(
            AsyncRequestFactory().get("/"),
            topic,
            transform=transform,
            heartbeat_seconds=WAIT,
        )
        async with within():
            frames = aiter(stream)
            while b"next-hello" not in await anext(frames):
                pass
            await apublish(topic, Patches(None).refresh(zone="results"))
            frame = await anext(frames)
            await frames.aclose()
            return frame

    late = asyncio.create_task(served("poll:1", long))
    await reading.wait()
    assert b"next-patches" in await served("poll:2", short)
    ended.set()
    assert b"next-patches" in await late
    assert len(rows) == 6


@pytest.mark.usefixtures("ws_available")
def test_sse_hello_announces_only_sse_even_with_a_websocket_mounted(
    memory_broker: MemoryBroker,
) -> None:
    publish("poll:2", Patches(None).refresh(zone="results"), on_commit=False)
    request = RequestFactory().get("/polls/stream/")
    stream = TopicStream(
        request, "poll:2", "poll:1", heartbeat_seconds=0.01, server_clock=lambda: 2.5
    )
    with SseReader(stream) as events:
        body = next(events).json()
    epoch = memory_broker.positions(["poll:2"])["poll:2"].epoch
    assert body == {
        "protocol": 2,
        "server_time": 2500,
        "topics": {
            "poll:2": {"epoch": epoch, "seq": 1},
            "poll:1": {"epoch": "", "seq": 0},
        },
        "transports": ["sse"],
    }


@pytest.mark.django_db()
def test_topic_stream_negotiates_a_private_session_bound_websocket_ticket(
    ws_available: None,
) -> None:
    request = RequestFactory().get("/polls/42/stream/", HTTP_X_NEXT_TRANSPORT="ws")
    request.session = SessionStore()

    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        response = _negotiate(request, "poll:42", authorize=_allow_topic)

    assert response.status_code == 200
    assert response["Cache-Control"] == "private, no-store"
    assert "Cookie" in response["Vary"]
    grant = _body(response)
    claims = verify_ticket(grant["ticket"], request.session.session_key)
    assert grant["protocol"] == 2
    assert grant["url"] == "/_next/ws/"
    assert claims.topics == ("poll:42",)
    assert claims.authorizer_ref == "tests.realtime.test_topics._allow_topic"


@pytest.mark.django_db()
def test_negotiation_warns_once_when_an_explicit_ws_has_no_socket_mounted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    request = RequestFactory().get("/polls/42/stream/", HTTP_X_NEXT_TRANSPORT="ws")
    request.session = SessionStore()
    transports._unmounted_warned.clear()

    with (
        override_websocket_mount(),
        override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}),
        caplog.at_level("WARNING", "next.realtime.transports"),
    ):
        _negotiate(request, "poll:42", authorize=_allow_topic)
        response = _negotiate(request, "poll:42", authorize=_allow_topic)
    transports._unmounted_warned.clear()

    assert response.status_code == 200
    warned = [
        record for record in caplog.records if record.name == "next.realtime.transports"
    ]
    assert len(warned) == 1


@pytest.mark.django_db()
def test_websocket_negotiation_falls_back_without_stable_topic_authorizer(
    ws_available: None,
) -> None:
    request = RequestFactory().get("/polls/42/stream/", HTTP_X_NEXT_TRANSPORT="ws")
    request.session = SessionStore()

    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        response = _negotiate(request, "poll:42")

    assert response.status_code == 406
    assert _body(response) == {"transport": "sse", "reason": "authorization"}


@pytest.mark.django_db()
def test_websocket_negotiation_without_get_or_ws_transport_is_refused(
    monkeypatch: pytest.MonkeyPatch, ws_available: None
) -> None:
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["sse"]}}):
        request = RequestFactory().get("/updates/", HTTP_X_NEXT_TRANSPORT="ws")
        response = _negotiate(request, "room", authorize=_allow_topic)
        assert response.status_code == 406
        assert _body(response) == {"error": "transport_unavailable"}

    transports.withdraw_websocket()
    request = RequestFactory().get("/updates/", HTTP_X_NEXT_TRANSPORT="ws")
    assert _negotiate(request, "room", authorize=_allow_topic).status_code == 406

    transports.announce_websocket()
    request = RequestFactory().post("/updates/", HTTP_X_NEXT_TRANSPORT="ws")
    response = _negotiate(request, "room", authorize=_allow_topic)
    assert response.status_code == 405
    assert response["Allow"] == "GET"


@pytest.mark.django_db()
def test_websocket_negotiation_rejects_unstable_callbacks_and_topics(
    ws_available: None,
) -> None:
    request = RequestFactory().get("/updates/", HTTP_X_NEXT_TRANSPORT="ws")
    request.session = SessionStore()

    def local_transform(_message):
        return None

    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        response = _negotiate(
            request, "room", transform=local_transform, authorize=_allow_topic
        )
        assert response.status_code == 406
        assert _body(response)["reason"] == "transform"

        def local_authorizer(_user, _topic):
            return True

        response = _negotiate(request, "room", authorize=local_authorizer)
        assert response.status_code == 406
        assert _body(response)["reason"] == "authorization"

        response = _negotiate(
            request, *[f"room:{index}" for index in range(65)], authorize=_allow_topic
        )
        assert response.status_code == 400

        response = _negotiate(request, "bad topic", authorize=_allow_topic)
        assert response.status_code == 400
        assert _body(response) == {"error": "invalid_topics"}


@pytest.mark.django_db()
def test_websocket_negotiation_without_a_session_to_bind_is_not_acceptable(
    monkeypatch: pytest.MonkeyPatch, ws_available: None
) -> None:
    monkeypatch.setattr(
        negotiation,
        "issue_ticket",
        create_autospec(
            negotiation.issue_ticket, side_effect=InvalidTicketError("session")
        ),
    )
    request = RequestFactory().get("/updates/", HTTP_X_NEXT_TRANSPORT="ws")
    request.session = SessionStore()
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        response = _negotiate(request, "room", authorize=_allow_topic)
    assert response.status_code == 406
    assert _body(response) == {"error": "session_unavailable"}


@pytest.mark.django_db()
def test_websocket_negotiation_accepts_stable_transform_and_explicit_references(
    ws_available: None,
) -> None:
    request = RequestFactory().get("/updates/", HTTP_X_NEXT_TRANSPORT="ws")
    request.session = SessionStore()
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        response = _negotiate(
            request,
            "room",
            transform="tests.realtime.test_topics._event_transform",
            authorize="tests.realtime.test_topics._allow_topic",
        )
    assert response.status_code == 200
    claims = verify_ticket(_body(response)["ticket"], request.session.session_key)
    assert claims.transform_ref == "tests.realtime.test_topics._event_transform"
    assert claims.authorizer_ref == "tests.realtime.test_topics._allow_topic"


@pytest.mark.django_db()
def test_websocket_negotiation_discovers_stable_callbacks_and_rejects_bad_paths(
    ws_available: None,
) -> None:
    request = RequestFactory().get("/updates/", HTTP_X_NEXT_TRANSPORT="ws")
    request.session = SessionStore()
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        response = _negotiate(
            request, "room", transform=_event_transform, authorize=_allow_topic
        )
        assert response.status_code == 200
        claims = verify_ticket(_body(response)["ticket"], request.session.session_key)
        assert claims.transform_ref == "tests.realtime.test_topics._event_transform"
        assert claims.authorizer_ref == "tests.realtime.test_topics._allow_topic"

        with pytest.raises(ImproperlyConfigured, match=r"transform=.* does not import"):
            TopicStream(
                request,
                "room",
                transform="missing.module.transform",
                authorize=_allow_topic,
            )
        with pytest.raises(ImproperlyConfigured, match=r"authorize=.* does not import"):
            TopicStream(request, "room", authorize="missing.module.authorizer")

        def renamed(message):
            return message

        renamed.__qualname__ = "renamed_away"
        response = _negotiate(
            request, "room", transform=renamed, authorize=_allow_topic
        )
        assert response.status_code == 406
        assert _body(response)["reason"] == "transform"
        with pytest.raises(ImproperlyConfigured, match="does not name a callable"):
            TopicStream(request, "room", presence="tests.realtime.test_topics._SKIP_ID")


_SKIP_ID = re.compile(r"[0-9a-f]{16}:1")
_HEARTBEAT = b": heartbeat\n\n"


def test_sync_topic_stream_transform_can_suppress_message(
    memory_broker: MemoryBroker, streams: LiveStreams
) -> None:
    request = RequestFactory().get("/polls/1/stream/")
    stream = TopicStream(
        request, "poll:1", transform=_suppress_message, heartbeat_seconds=0.001
    )
    with SseReader(stream) as events:
        assert next(events).event == "next-hello"
        publish("poll:1", Patches(None).refresh(zone="results"), on_commit=False)
        skipped = next(events)
    assert skipped.event == "next-skip"
    assert _SKIP_ID.match(str(skipped.id))
    assert skipped.json()["topic"] == "poll:1"
    assert skipped.json()["seq"] == 1
    assert streams.live(of=stream) == 0


def test_sync_topic_stream_transform_emits_envelope(
    memory_broker: MemoryBroker,
) -> None:
    request = RequestFactory().get("/polls/1/stream/")
    stream = TopicStream(
        request, "poll:1", transform=_event_transform, heartbeat_seconds=0.01
    )
    with SseReader(stream) as events:
        assert next(events).event == "next-hello"
        publish("poll:1", Patches(None).refresh(zone="results"), on_commit=False)
        frame = next(events)
    assert '"name":"poll:update"' in frame.data
    assert frame.json()["topic"] == "poll:1"
    assert frame.json()["seq"] == 1


async def test_async_topic_stream_uses_async_subscription_and_transform(
    memory_broker: MemoryBroker, streams: LiveStreams
) -> None:
    def transform(message):
        return Patches(None).event("poll:update", {"seq": message.seq})

    request = AsyncRequestFactory().get("/polls/1/stream/")
    stream = TopicStream(request, "poll:1", transform=transform, heartbeat_seconds=0.01)
    async with SseReader(stream) as events:
        assert (await anext(events)).event == "next-hello"
        pending = asyncio.ensure_future(anext(events))
        for _ in range(10):
            if streams.live("poll:1", of=stream):
                break
            await asyncio.sleep(0)
        assert streams.live("poll:1", of=stream) == 1
        await apublish("poll:1", Patches(None).refresh(zone="results"))
        frame = await pending
    assert frame.id is not None
    assert frame.event == "next-patches"
    assert '"name":"poll:update"' in frame.data
    assert frame.json()["topic"] == "poll:1"
    assert frame.json()["seq"] == 1
    assert streams.live(of=stream) == 0


async def test_async_topic_stream_idle_without_transform_emits_heartbeat(
    memory_broker: MemoryBroker, streams: LiveStreams
) -> None:
    request = AsyncRequestFactory().get("/polls/1/stream/")
    stream = TopicStream(request, "poll:1", heartbeat_seconds=0.001)
    iterator = stream.streaming_content.__aiter__()
    assert (await anext(iterator)).startswith(b"retry: ")
    while (chunk := await anext(iterator)) == _HEARTBEAT:
        pass
    assert chunk.startswith(b"event: next-hello")
    assert await anext(iterator) == _HEARTBEAT
    await stream._iterator.aclose()
    assert streams.live(of=stream) == 0


async def test_async_message_source_passes_timeout_and_untransformed_messages(
    memory_broker: MemoryBroker, streams: LiveStreams
) -> None:
    request = AsyncRequestFactory().get("/polls/1/stream/")
    stream = TopicStream(request, "poll:1", heartbeat_seconds=0.001)
    source = stream._async_messages(memory_broker)
    hello = await anext(source)
    assert hello.protocol == 2
    assert hello.topics == {"poll:1": ("", 0)}
    assert await anext(source) is None
    await apublish("poll:1", Patches(None).refresh(zone="results"))
    message = await anext_item(source)
    assert message is not None
    assert message.topic == "poll:1"
    assert await anext(source) is None
    await source.aclose()
    assert streams.live(of=stream) == 0


async def test_async_topic_stream_drops_a_client_that_stopped_reading(
    memory_broker: MemoryBroker,
) -> None:
    request = AsyncRequestFactory().get("/polls/1/stream/")
    stream = TopicStream(request, "poll:1", heartbeat_seconds=0.25)
    send = StalledSend(delivered=1)
    with capture_signals(
        stream_subscribed, stream_unsubscribed, where=of_connection(stream)
    ) as recorder:
        task = await serve_stream(stream, send)
    assert task.cancelled()
    assert send.bodies == [b"retry: 3000\n\n"]
    assert [event.signal for event in recorder] == [
        stream_subscribed,
        stream_unsubscribed,
    ]
    assert recorder.events[-1].kwargs["reason"] == "client"


def test_sync_message_source_exits_when_broker_iterator_finishes(
    memory_broker: MemoryBroker,
) -> None:
    request = RequestFactory().get("/polls/1/stream/")
    stream = TopicStream(request, "poll:1", heartbeat_seconds=0.01)
    message = memory_broker.publish(
        "poll:1", Patches(None).refresh(zone="results").envelope()
    )

    broker = create_autospec(BrokerBackend, instance=True)
    broker.subscribe.return_value = nullcontext(iter([message]))
    broker.positions.side_effect = lambda topics: {
        topic: Position("", 0) for topic in topics
    }
    items = list(stream._sync_messages(broker))
    assert items[0].protocol == 2
    assert items[1] == message


def test_topic_stream_subscription_precedes_the_position_snapshot(
    memory_broker: MemoryBroker, streams: LiveStreams, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = RequestFactory().get("/polls/1/stream/")
    stream = TopicStream(request, "poll:1", heartbeat_seconds=0.01)
    original_positions = memory_broker.positions
    calls: list[tuple[str, ...]] = []

    def publish_during_snapshot(topics):
        calls.append(tuple(topics))
        assert streams.live("poll:1", of=stream) == 1
        memory_broker.publish(
            "poll:1", Patches(None).refresh(zone="results").envelope()
        )
        return original_positions(topics)

    monkeypatch.setattr(memory_broker, "positions", publish_during_snapshot)
    source = stream._sync_messages(memory_broker)
    hello = next(source)
    message = next(source)
    source.close()
    assert calls == [("poll:1",)]
    assert hello.topics["poll:1"][1] == 1
    assert hello.topics["poll:1"][0] == message.epoch
    assert message.seq == 1
    assert streams.live(of=stream) == 0


class _TaggedStream(TopicStream):
    def __init__(self, request, *topics, tag: str, **options) -> None:
        super().__init__(request, *topics, **options)
        self.tag = tag


@pytest.mark.django_db()
def test_subclass_keyword_reaches_its_init_and_passes_the_negotiation(
    memory_broker: MemoryBroker, ws_available: None
) -> None:
    stream = _TaggedStream(RequestFactory().get("/"), "poll:1", tag="seen")
    assert stream.tag == "seen"
    request = RequestFactory().get("/updates/", HTTP_X_NEXT_TRANSPORT="ws")
    request.session = SessionStore()
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        stream = _TaggedStream(request, "room", tag="seen", authorize=_allow_topic)
        assert stream.tag == "seen"
        assert stream.render().status_code == 200


@pytest.mark.django_db()
def test_websocket_negotiation_of_a_subclass_runs_its_init(ws_available: None) -> None:
    class AuditedStream(TopicStream):
        def __init__(self, request, *topics, **options) -> None:
            super().__init__(request, *topics, **options)
            self.audited = True

    request = RequestFactory().get("/updates/", HTTP_X_NEXT_TRANSPORT="ws")
    request.session = SessionStore()
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        stream = AuditedStream(request, "room", authorize=_allow_topic)
        response = stream.render()
    assert stream.audited is True
    assert response.status_code == 200
    assert _body(response)["transport"] == "ws"


@pytest.mark.django_db()
def test_negotiation_renders_once_and_a_plain_stream_renders_itself(
    memory_broker: MemoryBroker, ws_available: None
) -> None:
    sse = TopicStream(RequestFactory().get("/"), "poll:1")
    assert sse.render() is sse
    request = RequestFactory().get("/updates/", HTTP_X_NEXT_TRANSPORT="ws")
    request.session = SessionStore()
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        stream = TopicStream(request, "room", authorize=_allow_topic)
        reply = stream.render()
    assert stream.render() is reply


@pytest.mark.django_db()
def test_negotiation_reply_keeps_the_headers_a_page_stamped_on_the_stream(
    ws_available: None,
) -> None:
    request = RequestFactory().get("/updates/", HTTP_X_NEXT_TRANSPORT="ws")
    request.session = SessionStore()
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        stream = TopicStream(request, "room", authorize=_allow_topic)
        stream["X-Robots-Tag"] = "noindex"
        stream["Cache-Control"] = "public"
        reply = stream.render()
    assert reply["X-Robots-Tag"] == "noindex"
    assert reply["Cache-Control"] == "private, no-store"
    assert reply["Content-Type"] == "application/json"
    assert list(stream.streaming_content) == [b"retry: 3000\n\n"]


@pytest.mark.django_db(transaction=True)
async def test_unrendered_async_negotiation_streams_no_frame(
    ws_available: None,
) -> None:
    request = AsyncRequestFactory().get("/updates/", headers={"X-Next-Transport": "ws"})
    stream = TopicStream(request, "room", authorize=_allow_topic)
    body = [chunk async for chunk in stream.streaming_content]
    assert body == [b"retry: 3000\n\n"]


def _negotiating_view(request):
    return TopicStream(request, "room", authorize=_allow_topic)


_seen: list[object] = []


def _recording_topic(user: object, _topic: str) -> bool:
    _seen.append(getattr(user, "pk", None))
    return True


def _streaming_view(request):
    return TopicStream(
        request, "poll:1", authorize=_recording_topic, heartbeat_seconds=60
    )


class _BearerMiddleware:
    """Set the user a bearer header names, as a project's token middleware does."""

    def __init__(self, get_response) -> None:
        self.get_response = get_response

    def __call__(self, request) -> HttpResponseBase:
        name = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if name:
            request.user = get_user_model().objects.get(username=name)
        return self.get_response(request)


urlpatterns = [path("stream/", _negotiating_view), path("sse/", _streaming_view)]


@pytest.mark.django_db()
@override_settings(ROOT_URLCONF=__name__)
def test_django_serves_the_rendered_ticket_reply(ws_available: None, client) -> None:
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        response = client.get("/stream/", HTTP_X_NEXT_TRANSPORT="ws")
    assert isinstance(response, JsonResponse)
    assert response.status_code == 200
    assert response.json()["transport"] == "ws"


@pytest.mark.django_db(transaction=True)
@override_settings(ROOT_URLCONF=__name__)
async def test_django_serves_the_rendered_ticket_reply_under_asgi(
    ws_available: None,
) -> None:
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        response = await AsyncClient().get(
            "/stream/", headers={"X-Next-Transport": "ws"}
        )
    assert response.status_code == 200
    assert response.json()["transport"] == "ws"


@pytest.mark.django_db(transaction=True)
def test_async_negotiation_reply_is_a_plain_json_response(ws_available: None) -> None:
    request = AsyncRequestFactory().get("/updates/", headers={"X-Next-Transport": "ws"})
    request.session = SessionStore()
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        response = _negotiate(request, "room", authorize=_allow_topic)
    assert not response.streaming
    assert _body(response)["transport"] == "ws"


@pytest.mark.django_db()
def test_websocket_negotiation_falls_back_for_an_oversized_reference(
    ws_available: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(negotiation, "MAX_REFERENCE_LENGTH", 8)
    request = RequestFactory().get("/updates/", HTTP_X_NEXT_TRANSPORT="ws")
    request.session = SessionStore()
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        response = _negotiate(request, "room", authorize=_allow_topic)
    assert response.status_code == 406
    assert _body(response) == {"transport": "sse", "reason": "authorization"}


def test_topic_stream_without_heartbeat_uses_the_sse_option(
    memory_broker: MemoryBroker,
) -> None:
    request = RequestFactory().get("/polls/1/stream/")
    backend = {
        "BACKEND": "next.partial.JsonPartialProtocolBackend",
        "OPTIONS": {"SSE": {"HEARTBEAT_SECONDS": 7}},
    }
    config = {"PARTIAL_BACKENDS": [backend], "REALTIME": {"HEARTBEAT": 3}}
    with override_settings(NEXT_FRAMEWORK=config):
        stream = TopicStream(request, "poll:1")
    assert stream._subscription_timeout == 7.0
    assert stream._heartbeat_seconds == 7.0


async def test_async_topic_stream_transform_can_suppress_message(
    memory_broker: MemoryBroker, streams: LiveStreams, monkeypatch: pytest.MonkeyPatch
) -> None:
    subscribed = asyncio.Event()
    original_asubscribe = memory_broker.asubscribe

    @asynccontextmanager
    async def observed_asubscribe(topics, **options):
        async with original_asubscribe(topics, **options) as stream:
            subscribed.set()
            yield stream

    monkeypatch.setattr(memory_broker, "asubscribe", observed_asubscribe)
    request = AsyncRequestFactory().get("/polls/1/stream/")
    stream = TopicStream(
        request, "poll:1", transform=_suppress_message, heartbeat_seconds=0.1
    )
    async with SseReader(stream) as events:
        assert (await anext(events)).event == "next-hello"
        pending = asyncio.ensure_future(anext(events))
        await asyncio.wait_for(subscribed.wait(), timeout=1)
        await apublish("poll:1", Patches(None).refresh(zone="results"))
        skipped = await pending
    assert skipped.event == "next-skip"
    assert _SKIP_ID.match(str(skipped.id))
    assert streams.live(of=stream) == 0


@pytest.mark.parametrize("seconds", [0, -1, math.inf, math.nan, True, "fast"])
def test_topic_stream_invalid_heartbeat_raises(seconds: object) -> None:
    request = RequestFactory().get("/polls/1/stream/")
    with pytest.raises(ValueError, match="positive finite"):
        TopicStream(request, "poll:1", heartbeat_seconds=seconds)


def test_topic_stream_missing_or_invalid_topic_raises() -> None:
    request = RequestFactory().get("/polls/1/stream/")
    with pytest.raises(ValueError, match="at least one topic"):
        TopicStream(request)
    with pytest.raises(ValueError, match="Invalid realtime topic"):
        TopicStream(request, "bad topic")


_END_FRAME = b'event: next-end\ndata: {"code":"auth"}\n\n'


def test_sync_topic_stream_closes_before_subscribing_when_access_is_denied(
    memory_broker: MemoryBroker, streams: LiveStreams
) -> None:
    request = RequestFactory().get("/polls/1/stream/")
    stream = TopicStream(
        request, "poll:1", authorize=lambda _user, _topic: False, heartbeat_seconds=1
    )
    chunks = list(stream.streaming_content)
    assert len(chunks) == 2
    assert chunks[0].startswith(b"retry: ")
    assert chunks[1] == _END_FRAME
    assert streams.live(of=stream) == 0


def test_sync_topic_stream_closes_once_the_authorizer_revokes_access(
    memory_broker: MemoryBroker, streams: LiveStreams
) -> None:
    allowed = [True]
    calls: list[str] = []

    def authorize(_user: object, topic: str) -> bool:
        calls.append(topic)
        return allowed[0]

    request = RequestFactory().get("/polls/1/stream/")
    stream = TopicStream(
        request, "poll:1", authorize=authorize, heartbeat_seconds=0.001
    )
    with SseReader(stream) as events:
        assert next(events).event == "next-hello"
        allowed[0] = False
        rest = list(events)
    assert rest == [SseEvent("next-end", '{"code":"auth"}')]
    assert calls[-1] == "poll:1"
    assert len(calls) >= 2
    assert streams.live(of=stream) == 0


def test_topic_stream_rechecks_access_at_most_once_per_heartbeat(
    memory_broker: MemoryBroker, streams: LiveStreams
) -> None:
    calls: list[str] = []

    def authorize(_user: object, topic: str) -> bool:
        calls.append(topic)
        return True

    request = RequestFactory().get("/polls/1/stream/")
    stream = TopicStream(request, "poll:1", authorize=authorize, heartbeat_seconds=60)
    with SseReader(stream) as events:
        next(events)
        for _ in range(3):
            publish("poll:1", Patches(None).refresh(zone="results"), on_commit=False)
            assert next(events).event == "next-patches"
    assert calls == ["poll:1"]
    assert streams.live(of=stream) == 0


@pytest.fixture()
def signed_in_request(transactional_db: None) -> ASGIRequest:
    user = get_user_model().objects.create_user(username="reader", password="x")
    request = AsyncRequestFactory().get("/polls/1/stream/")
    request.session = SessionStore()
    request.user = user
    store = request.session
    store[SESSION_KEY] = str(user.pk)
    store[BACKEND_SESSION_KEY] = "django.contrib.auth.backends.ModelBackend"
    store[HASH_SESSION_KEY] = user.get_session_auth_hash()
    store.save()
    return request


async def _rest(events: SseReader) -> list[SseEvent]:
    return [event async for event in events]


@pytest.mark.django_db(transaction=True)
async def test_async_topic_stream_closes_after_logout(
    memory_broker: MemoryBroker, streams: LiveStreams, signed_in_request: ASGIRequest
) -> None:
    store = signed_in_request.session
    stream = TopicStream(
        signed_in_request, "poll:1", authorize=_allow_topic, heartbeat_seconds=0.25
    )
    events = SseReader(stream)
    assert (await anext(events)).event == "next-hello"
    reading = asyncio.ensure_future(_rest(events))
    await sync_to_async(store.flush)()
    assert await reading == []
    assert streams.live(of=stream) == 0
    await until_loop(lambda: asyncio.all_tasks() == {asyncio.current_task()})


async def test_async_topic_stream_denial_closes_before_subscribing(
    memory_broker: MemoryBroker, streams: LiveStreams
) -> None:
    request = AsyncRequestFactory().get("/polls/1/stream/")
    stream = TopicStream(
        request, "poll:1", authorize=lambda _u, _t: False, heartbeat_seconds=1
    )
    # The verdict runs on the thread pool, so a slow one is bridged by heartbeats.
    with capture_signals(stream_subscribed, where=of_connection(stream)) as subscribed:
        chunks = [
            chunk async for chunk in stream.streaming_content if chunk != _HEARTBEAT
        ]
    assert chunks[0].startswith(b"retry: ")
    assert chunks[1:] == [_END_FRAME]
    assert subscribed.events == []
    assert streams.live(of=stream) == 0


async def test_async_topic_stream_revokes_on_a_message_and_runs_transform_off_loop(
    memory_broker: MemoryBroker, streams: LiveStreams, clock: ServerClock
) -> None:
    allowed = [True]
    threads: list[bool] = []

    def authorize(_user: object, _topic: str) -> bool:
        return allowed[0]

    def transform(message):
        threads.append(threading.current_thread() is threading.main_thread())
        return Patches(None).event("poll:update", {"seq": message.seq})

    request = AsyncRequestFactory().get("/polls/1/stream/")
    stream = TopicStream(
        request,
        "poll:1",
        transform=transform,
        authorize=authorize,
        heartbeat_seconds=0.001,
    )
    source = stream._async_messages(memory_broker)
    assert isinstance(await anext(source), StreamHello)
    await apublish("poll:1", Patches(None).refresh(zone="results"))
    item = await anext_item(source)
    assert item.envelope.ops[0].extras["name"] == "poll:update"
    allowed[0] = False
    clock.advance(0.01)
    await apublish("poll:1", Patches(None).refresh(zone="results"))
    assert [item async for item in source] == [StreamEnd("auth")]
    assert streams.live(of=stream) == 0
    assert threads == [False]


async def test_async_topic_stream_awaits_an_async_transform_on_the_loop(
    memory_broker: MemoryBroker, streams: LiveStreams
) -> None:
    threads: list[bool] = []

    async def transform(message):
        threads.append(threading.current_thread() is threading.main_thread())
        return Patches(None).event("poll:update", {"seq": message.seq})

    request = AsyncRequestFactory().get("/polls/1/stream/")
    stream = TopicStream(
        request, "poll:1", transform=transform, heartbeat_seconds=0.001
    )
    source = stream._async_messages(memory_broker)
    assert isinstance(await anext(source), StreamHello)
    await apublish("poll:1", Patches(None).refresh(zone="results"))
    item = await anext_item(source)
    assert item.envelope.ops[0].extras["name"] == "poll:update"
    await source.aclose()
    assert threads == [True]
    assert streams.live(of=stream) == 0


class _DroppingBroker(MemoryBroker):
    def __init__(self, failure: OSError) -> None:
        super().__init__()
        self.failure = failure

    @contextmanager
    def subscribe(self, topics, **options):
        raise self.failure
        yield

    @asynccontextmanager
    async def asubscribe(self, topics, **options):
        raise self.failure
        yield


@pytest.fixture(
    params=[
        pytest.param((BrokerConnectionError("reconnected"), "INFO"), id="dropped"),
        pytest.param((ConnectionRefusedError(), "WARNING"), id="refused"),
        pytest.param((OSError("unreachable"), "WARNING"), id="os"),
    ]
)
def dropping_broker(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> Iterator[None]:
    """Serve a broker that is away, whose loss a stream logs at the level it names."""
    failure, level = request.param
    connections = {"RECONNECT": 0.05}
    caplog.set_level("INFO", logger="next.realtime.lifecycle")
    with override_next_settings(REALTIME={"CONNECTIONS": connections}):
        monkeypatch.setattr(broker_manager, "_backend", _DroppingBroker(failure))
        yield
    told = [
        record
        for record in caplog.get_records("call")
        if record.name == "next.realtime.lifecycle"
    ]
    assert [record.levelname for record in told] == [level]


class _BreakingBroker(MemoryBroker):
    """A broker whose subscription fails as it is left."""

    def __init__(self, failure: OSError) -> None:
        super().__init__()
        self.failure = failure

    @contextmanager
    def subscribe(self, topics, **options):
        with super().subscribe(topics, **options) as items:
            try:
                yield items
            finally:
                raise self.failure

    @asynccontextmanager
    async def asubscribe(self, topics, **options):
        async with super().asubscribe(topics, **options) as items:
            try:
                yield items
            finally:
                raise self.failure


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(BrokerConnectionError("gone"), id="dropped"),
        pytest.param(OSError("reset"), id="os"),
    ],
)
class TestLeavingABreakingBroker:
    """A client that left ends its stream as a client, whatever the broker raises."""

    def test_a_sync_stream_ends_clean(self, failure: OSError) -> None:
        stream = TopicStream(RequestFactory().get("/"), "poll:1", heartbeat_seconds=1)
        source = stream._sync_messages(_BreakingBroker(failure))
        with capture_signals(stream_unsubscribed, where=of_connection(stream)) as left:
            assert isinstance(next(source), StreamHello)
            source.close()
        assert [event.kwargs["reason"] for event in left.events] == ["client"]

    @pytest.mark.parametrize(
        "awaited",
        [
            pytest.param((b"next-hello",), id="hello"),
            pytest.param((b"next-hello", b": heartbeat"), id="heartbeat"),
        ],
    )
    async def test_an_async_stream_ends_clean(
        self,
        monkeypatch: pytest.MonkeyPatch,
        failure: OSError,
        awaited: tuple[bytes, ...],
    ) -> None:
        monkeypatch.setattr(broker_manager, "_backend", _BreakingBroker(failure))
        stream = TopicStream(
            AsyncRequestFactory().get("/"), "poll:1", heartbeat_seconds=0.05
        )
        with capture_signals(stream_unsubscribed, where=of_connection(stream)) as left:
            frames = aiter(stream)
            for part in awaited:
                while part not in await anext(frames):
                    pass
            await frames.aclose()
        assert [event.kwargs["reason"] for event in left.events] == ["client"]

    async def test_a_cancelled_reader_gets_no_parting_frame(
        self, failure: OSError
    ) -> None:
        stream = TopicStream(
            AsyncRequestFactory().get("/"), "poll:1", heartbeat_seconds=WAIT
        )
        source = stream._async_messages(_BreakingBroker(failure))
        with capture_signals(stream_unsubscribed, where=of_connection(stream)) as left:
            assert isinstance(await anext(source), StreamHello)
            pull = asyncio.ensure_future(anext(source, None))
            await asyncio.sleep(0.01)
            pull.cancel()
            [read] = await asyncio.gather(pull, return_exceptions=True)
        assert not isinstance(read, StreamRetry)
        assert [event.kwargs["reason"] for event in left.events] == ["client"]


def _returns_within(frames: list[bytes]) -> int:
    """Return the milliseconds the last of the two `retry` frames of a stream names."""
    opening, last = frames
    assert opening == b"retry: 3000\n\n"
    return _named_delay(last)


def _named_delay(frame: bytes) -> int:
    named = re.fullmatch(rb"retry: (\d+)\n\n", frame)
    assert named is not None
    return int(named[1])


@pytest.mark.usefixtures("dropping_broker")
def test_sync_topic_stream_ends_on_the_reconnect_bound_once_the_broker_is_lost() -> (
    None
):
    request = RequestFactory().get("/polls/1/stream/")
    stream = TopicStream(request, "poll:1", heartbeat_seconds=1)
    with capture_signals(sse_stream_closed, where=of_request(request)) as closed:
        assert _returns_within(list(stream)) == 50
    assert closed.events[0].kwargs["envelopes_sent"] == 0


@pytest.mark.usefixtures("dropping_broker")
async def test_async_topic_stream_ends_on_a_retry_once_the_broker_is_lost() -> None:
    request = AsyncRequestFactory().get("/polls/1/stream/")
    stream = TopicStream(request, "poll:1", heartbeat_seconds=1)
    frames = [frame async for frame in stream]
    assert _returns_within(frames) == 50


@pytest.mark.parametrize("factory", [RequestFactory, AsyncRequestFactory])
def test_a_topic_stream_promises_its_heartbeat(
    factory: type[RequestFactory], memory_broker: MemoryBroker
) -> None:
    stream = TopicStream(factory().get("/"), "poll:1", heartbeat_seconds=12.5)
    assert stream["X-Next-Heartbeat"] == "12.5"


@pytest.mark.usefixtures("ws_available")
def test_a_negotiation_promises_no_heartbeat() -> None:
    request = RequestFactory().get("/", headers={"X-Next-Transport": "ws"})
    reply = _negotiate(request, "poll:1", authorize=None)
    assert reply.status_code == 406
    assert "X-Next-Heartbeat" not in reply


@pytest.mark.parametrize("factory", [RequestFactory, AsyncRequestFactory])
def test_a_silent_recheck_keeps_a_topic_stream_for_one_more_interval(
    factory: type[RequestFactory],
    memory_broker: MemoryBroker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    answers = iter([True, ConnectionResetError(), True, *[TimeoutError()] * 2])

    def authorize(_user: object, _topic: str) -> bool:
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    stream = TopicStream(
        factory().get("/"), "poll:1", authorize=authorize, heartbeat_seconds=0.001
    )

    with capture_signals(stream_unsubscribed, where=of_connection(stream)) as ended:
        frames = _drained(stream)
    assert _named_delay(frames[-1]) == 5000
    assert next(answers, None) is None
    assert [event.kwargs["reason"] for event in ended.events] == ["error"]
    told = messages(caplog, "next.realtime.access")
    assert ["stands" in line for line in told] == [True, False]


@pytest.mark.parametrize("factory", [RequestFactory, AsyncRequestFactory])
def test_a_silent_first_check_ends_a_topic_stream_on_the_reconnect_bound(
    factory: type[RequestFactory],
    memory_broker: MemoryBroker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def authorize(_user: object, _topic: str) -> bool:
        raise ConnectionResetError

    stream = TopicStream(factory().get("/"), "poll:1", authorize=authorize)
    assert _returns_within(_drained(stream)) == 5000
    assert len(messages(caplog, "next.realtime.access")) == 1


def _drained(stream: TopicStream) -> list[bytes]:
    async def drain() -> list[bytes]:
        return [frame async for frame in stream]

    return asyncio.run(drain()) if stream.is_async else list(stream)


def _anonymous_session_request(factory):
    request = factory.get("/polls/1/stream/")
    request.session = SessionStore()
    request.session.create()
    request.user = AnonymousUser()
    return request


@pytest.mark.django_db(transaction=True)
def test_sync_anonymous_session_rotation_ends_without_an_end_frame(
    memory_broker: MemoryBroker, streams: LiveStreams
) -> None:
    request = _anonymous_session_request(RequestFactory())
    stream = TopicStream(request, "poll:1", heartbeat_seconds=0.001)
    events = SseReader(stream)
    assert next(events).event == "next-hello"
    SessionStore(session_key=request.session.session_key).cycle_key()
    assert list(events) == []
    assert streams.live(of=stream) == 0


@pytest.fixture()
def anonymous_request(transactional_db: None) -> ASGIRequest:
    return _anonymous_session_request(AsyncRequestFactory())


@pytest.mark.django_db(transaction=True)
async def test_async_anonymous_session_rotation_ends_without_an_end_frame(
    memory_broker: MemoryBroker, streams: LiveStreams, anonymous_request: ASGIRequest
) -> None:
    stream = TopicStream(anonymous_request, "poll:1", heartbeat_seconds=0.25)
    events = SseReader(stream)
    assert (await anext(events)).event == "next-hello"
    store = SessionStore(session_key=anonymous_request.session.session_key)
    reading = asyncio.ensure_future(_rest(events))
    await sync_to_async(store.cycle_key)()
    assert await reading == []
    assert streams.live(of=stream) == 0


def _stale_anonymous_request(factory):
    request = _anonymous_session_request(factory)
    SessionStore(session_key=request.session.session_key).delete()
    return request


@pytest.mark.django_db(transaction=True)
def test_sync_stale_anonymous_cookie_at_open_still_streams(
    memory_broker: MemoryBroker, streams: LiveStreams
) -> None:
    request = _stale_anonymous_request(RequestFactory())
    stream = TopicStream(
        request, "poll:1", authorize=_allow_topic, heartbeat_seconds=60
    )
    with SseReader(stream) as events:
        assert next(events).event == "next-hello"
        publish("poll:1", Patches(None).refresh(zone="results"), on_commit=False)
        assert next(events).event == "next-patches"
    assert streams.live(of=stream) == 0


@pytest.fixture()
def stale_request(transactional_db: None) -> ASGIRequest:
    return _stale_anonymous_request(AsyncRequestFactory())


@pytest.mark.django_db(transaction=True)
async def test_async_stale_anonymous_cookie_at_open_still_streams(
    memory_broker: MemoryBroker, streams: LiveStreams, stale_request: ASGIRequest
) -> None:
    stream = TopicStream(
        stale_request, "poll:1", authorize=_allow_topic, heartbeat_seconds=60
    )
    async with SseReader(stream) as events:
        assert (await anext(events)).event == "next-hello"
        await apublish("poll:1", Patches(None).refresh(zone="results"))
        assert (await anext(events)).event == "next-patches"
    assert streams.live(of=stream) == 0


@pytest.mark.django_db(transaction=True)
def test_stale_cookie_of_an_authenticated_user_is_a_revocation(
    memory_broker: MemoryBroker, streams: LiveStreams
) -> None:
    user = get_user_model().objects.create_user(username="gone", password="x")
    request = _stale_anonymous_request(RequestFactory())
    request.user = user
    stream = TopicStream(request, "poll:1", authorize=_allow_topic, heartbeat_seconds=1)
    chunks = list(stream.streaming_content)
    assert len(chunks) == 1
    assert chunks[0].startswith(b"retry: ")
    assert streams.live(of=stream) == 0


@pytest.mark.django_db(transaction=True)
def test_websocket_negotiation_replaces_a_stale_anonymous_cookie(
    ws_available: None,
) -> None:
    request = _stale_anonymous_request(RequestFactory())
    request.META["HTTP_X_NEXT_TRANSPORT"] = "ws"
    stale = request.session.session_key
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        response = _negotiate(request, "room", authorize=_allow_topic)
    grant = _body(response)
    assert response.status_code == 200
    assert request.session.session_key != stale
    assert request.session.modified is True
    fresh = SessionStore(session_key=request.session.session_key)
    assert verify_ticket(grant["ticket"], fresh.session_key).topics == ("room",)


_NAME_GUEST = "tests.realtime.test_topics._name_guest"


@pytest.mark.django_db()
@pytest.mark.parametrize(
    ("presence", "expected"),
    [
        (False, False),
        (True, True),
        (_name_guest, _NAME_GUEST),
        (_NAME_GUEST, _NAME_GUEST),
    ],
    ids=["off", "count", "callable", "dotted"],
)
def test_websocket_ticket_carries_the_stream_presence(
    ws_available: None, presence: object, expected: object
) -> None:
    request = RequestFactory().get("/updates/", HTTP_X_NEXT_TRANSPORT="ws")
    request.session = SessionStore()
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        response = _negotiate(
            request, "room", authorize=_allow_topic, presence=presence
        )
    assert response.status_code == 200
    claims = verify_ticket(_body(response)["ticket"], request.session.session_key)
    assert claims.presence == expected


@pytest.mark.django_db()
def test_websocket_negotiation_falls_back_for_an_unstable_identify(
    ws_available: None,
) -> None:
    request = RequestFactory().get("/updates/", HTTP_X_NEXT_TRANSPORT="ws")
    request.session = SessionStore()
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        response = _negotiate(
            request, "room", authorize=_allow_topic, presence=lambda _u, _t: None
        )
    assert response.status_code == 406
    assert _body(response) == {"transport": "sse", "reason": "presence"}


def _django_lazy_user(request: object) -> object:
    """Install the lazy user Django's `AuthenticationMiddleware` gives a request."""
    AuthenticationMiddleware(lambda _request: JsonResponse({})).process_request(request)
    return request.user


_OLD_SECRET = "old-secret-" + "o" * 50
_NEW_SECRET = "new-secret-" + "n" * 50


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_fallback_secret_stream_loads_the_lazy_user_without_cycling_the_key(
    memory_broker: MemoryBroker, mode: str
) -> None:
    with override_settings(SECRET_KEY=_OLD_SECRET, SECRET_KEY_FALLBACKS=[]):
        user, session = signed_in_session("rotated")
    key = session.session_key
    seen: list[object] = []

    def authorizer(current: object, _topic: str) -> bool:
        seen.append(getattr(current, "pk", None))
        return True

    factory = RequestFactory() if mode == "sync" else AsyncRequestFactory()
    request = factory.get("/polls/1/stream/")
    request.session = SessionStore(session_key=key)
    original = _django_lazy_user(request)

    def read_sync() -> list[str]:
        stream = TopicStream(request, "poll:1", authorize=authorizer)
        with SseReader(stream) as events:
            hello = next(events).event
            publish("poll:1", Patches(None).refresh(zone="results"), on_commit=False)
            return [hello, next(events).event]

    async def read_async() -> list[str]:
        stream = TopicStream(request, "poll:1", authorize=authorizer)
        async with SseReader(stream) as events:
            hello = (await anext(events)).event
            await apublish("poll:1", Patches(None).refresh(zone="results"))
            return [hello, (await anext(events)).event]

    with override_settings(SECRET_KEY=_NEW_SECRET, SECRET_KEY_FALLBACKS=[_OLD_SECRET]):
        read = read_sync() if mode == "sync" else asyncio.run(read_async())
    assert read == ["next-hello", "next-patches"]
    assert seen == [user.pk]
    assert request.user is original
    assert isinstance(request.session, SessionView)
    assert request.session.session_key == key
    assert SessionStore().exists(key)


@pytest.mark.django_db(transaction=True)
def test_lazy_user_of_a_session_gone_at_open_streams_as_anonymous(
    memory_broker: MemoryBroker,
) -> None:
    request = _stale_anonymous_request(RequestFactory())
    original = _django_lazy_user(request)
    seen: list[bool] = []

    def authorizer(current: object, _topic: str) -> bool:
        seen.append(current.is_authenticated)
        return True

    stream = TopicStream(request, "poll:1", authorize=authorizer, heartbeat_seconds=60)
    with SseReader(stream) as events:
        assert next(events).event == "next-hello"
    assert seen == [False]
    assert request.user is original


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_subscribed_receiver_reads_the_session_user_off_the_request(
    memory_broker: MemoryBroker, mode: str
) -> None:
    user, session = signed_in_session("subscriber")
    key = session.session_key
    factory = RequestFactory() if mode == "sync" else AsyncRequestFactory()
    request = factory.get("/polls/1/stream/")
    request.session = SessionStore(session_key=key)
    original = _django_lazy_user(request)
    heard: list[object] = []

    def receiver(**kwargs: object) -> None:
        if kwargs["request"] is request:
            heard.append(kwargs["request"].user.pk)

    async def read_async() -> str:
        stream = TopicStream(request, "poll:1", heartbeat_seconds=60)
        async with SseReader(stream) as events:
            return (await anext(events)).event

    def read_sync() -> str:
        stream = TopicStream(request, "poll:1", heartbeat_seconds=60)
        with SseReader(stream) as events:
            return next(events).event

    stream_subscribed.connect(receiver, weak=False)
    try:
        hello = read_sync() if mode == "sync" else asyncio.run(read_async())
    finally:
        stream_subscribed.disconnect(receiver)
    assert hello == "next-hello"
    assert heard == [user.pk]
    assert request.user is original
    assert SessionStore().exists(key)


@pytest.mark.django_db(transaction=True)
def test_user_the_page_guard_loaded_is_kept_as_is(memory_broker: MemoryBroker) -> None:
    user, session = signed_in_session("subscriber")
    key = session.session_key
    request = RequestFactory().get("/polls/1/stream/")
    request.session = SessionStore(session_key=key)
    request.user = original = SimpleLazyObject(lambda: user)
    assert request.user.pk == user.pk
    with capture_signals(stream_subscribed, where=of_request(request)) as recorder:
        stream = TopicStream(request, "poll:1", heartbeat_seconds=60)
        with SseReader(stream) as events:
            assert next(events).event == "next-hello"
    assert request.user is original
    [subscribed] = recorder.events
    assert subscribed.kwargs["user"] is original


def _otp_user(inner: object) -> object:
    """Resolve the inner user and mark it verified, as an OTP middleware does."""
    inner.is_verified = lambda: True
    return inner


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_foreign_lazy_user_is_left_on_the_request_and_streamed(
    memory_broker: MemoryBroker, mode: str
) -> None:
    user, session = signed_in_session("verified")
    factory = RequestFactory() if mode == "sync" else AsyncRequestFactory()
    request = factory.get("/polls/1/stream/")
    request.session = SessionStore(session_key=session.session_key)
    inner = _django_lazy_user(request)
    request.user = original = SimpleLazyObject(partial(_otp_user, inner))
    heard: list[tuple[object, object, bool]] = []

    def receiver(**kwargs: object) -> None:
        if kwargs["request"] is not request:
            return
        current = kwargs["user"]
        heard.append((current, current.pk, current.is_verified()))

    def read_sync() -> str:
        stream = TopicStream(request, "poll:1", heartbeat_seconds=60)
        assert request.user is original
        with SseReader(stream) as events:
            return next(events).event

    async def read_async() -> str:
        stream = TopicStream(request, "poll:1", heartbeat_seconds=60)
        assert request.user is original
        async with SseReader(stream) as events:
            return (await anext(events)).event

    stream_subscribed.connect(receiver, weak=False)
    try:
        hello = read_sync() if mode == "sync" else asyncio.run(read_async())
    finally:
        stream_subscribed.disconnect(receiver)
    assert hello == "next-hello"
    assert heard == [(original, user.pk, True)]
    assert request.user is original


_CHAIN = [
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    f"{__name__}._BearerMiddleware",
]


@pytest.mark.django_db(transaction=True)
@override_settings(ROOT_URLCONF=__name__, MIDDLEWARE=_CHAIN)
def test_sse_through_the_middleware_loads_a_fallback_user_and_keeps_the_key(
    memory_broker: MemoryBroker, client
) -> None:
    with override_settings(SECRET_KEY=_OLD_SECRET, SECRET_KEY_FALLBACKS=[]):
        user, session = signed_in_session("chained")
    key = session.session_key
    stored = dict(SessionStore(key).load())
    _seen.clear()
    client.cookies["sessionid"] = key
    with override_settings(SECRET_KEY=_NEW_SECRET, SECRET_KEY_FALLBACKS=[_OLD_SECRET]):
        response = client.get("/sse/")
        with SseReader(response) as events:
            assert next(events).event == "next-hello"
    assert _seen == [user.pk]
    assert "sessionid" not in response.cookies
    assert dict(SessionStore(key).load()) == stored


@pytest.mark.django_db(transaction=True)
@override_settings(ROOT_URLCONF=__name__, MIDDLEWARE=_CHAIN)
def test_sse_through_the_middleware_keeps_the_user_a_project_set(
    memory_broker: MemoryBroker, client
) -> None:
    bearer = get_user_model().objects.create_user("bearer-owner")
    _seen.clear()
    response = client.get("/sse/", headers={"Authorization": "Bearer bearer-owner"})
    with SseReader(response) as events:
        assert next(events).event == "next-hello"
    assert _seen == [bearer.pk]


@pytest.mark.django_db(transaction=True)
@override_settings(ROOT_URLCONF=__name__, MIDDLEWARE=_CHAIN)
def test_socket_ticket_negotiated_through_the_middleware_subscribes(
    ws_available: None, memory_broker: MemoryBroker, client
) -> None:
    _user, session = signed_in_session("socket-owner")
    key = session.session_key
    stored = dict(SessionStore(key).load())
    client.cookies["sessionid"] = key
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": ["ws"]}}):
        reply = client.get("/stream/", headers={"X-Next-Transport": "ws"})
        token = reply.json()["ticket"]

        async def subscribe() -> dict[str, object]:
            communicator = WebSocketCommunicator(
                WebSocketApp(),
                "/_next/ws/",
                headers=[
                    (b"host", b"testserver"),
                    (b"origin", b"http://testserver"),
                    (b"cookie", f"sessionid={key}".encode()),
                ],
                timeout=5,
            )
            connected, _ = await communicator.connect()
            assert connected
            await communicator.send_json_to({"type": "sub", "ticket": token})
            hello = await communicator.receive_json_from()
            await communicator.disconnect()
            return hello

        hello = asyncio.run(subscribe())
    assert hello["type"] == "hello"
    assert "sessionid" not in reply.cookies
    assert dict(SessionStore(key).load()) == stored
    assert verify_ticket(token, key).topics == ("room",)
