import asyncio
import threading
from collections.abc import AsyncIterator, Callable, Generator, Iterator, MutableMapping
from contextlib import aclosing, contextmanager
from types import ModuleType, SimpleNamespace

import django
import pytest
from asgiref.sync import sync_to_async
from django.contrib.sessions.models import Session
from django.core.exceptions import ImproperlyConfigured
from django.core.handlers.asgi import ASGIHandler
from django.core.signals import request_finished
from django.db import connections
from django.http import HttpRequest
from django.test import AsyncRequestFactory, RequestFactory, override_settings
from django.urls import path

from next.partial import Envelope, JsonPartialProtocolBackend, Patches, PatchEventStream
from next.partial.manager import partial_backend_manager
from next.partial.signals import sse_stream_closed, sse_stream_opened
from next.partial.sse import _retry_ms, sse_heartbeat_seconds
from next.partial.stream import StreamEnd, StreamMeta
from next.testing import capture_signals, of_request
from tests.support.logs import logged
from tests.support.sse import StalledSend, of_response, serve_stream


# Django 6.1 sends inside the handler's TaskGroup body, so a cancelled send leaves it.
_CANCEL_ESCAPES_HANDLER = django.VERSION >= (6, 1)


@contextmanager
def _partial_backend_config(backends: list[dict]) -> Generator[None]:
    """Activate a PARTIAL_BACKENDS config with a manager reset around it."""
    with override_settings(NEXT_FRAMEWORK={"PARTIAL_BACKENDS": backends}):
        partial_backend_manager.reset()
        try:
            yield
        finally:
            partial_backend_manager.reset()


@pytest.fixture()
def request_obj() -> object:
    """Return a bare WSGI GET request to bind a sync stream to."""
    return RequestFactory().get("/polls/7/stream/")


@pytest.fixture()
def async_request_obj() -> object:
    """Return a bare ASGI GET request to bind an async stream to.

    Django buffers an async iterator under WSGI, so the source-kind guard needs ASGI.
    """
    return AsyncRequestFactory().get("/polls/7/stream/")


def _consume(response: PatchEventStream) -> list[bytes]:
    """Drain the sync streaming content into a list of byte frames."""
    return list(response.streaming_content)


async def _aconsume(response: PatchEventStream) -> list[bytes]:
    """Drain the async streaming content into a list of byte frames."""
    return [frame async for frame in response.streaming_content]


def _patches(*, echo_of: str | None = None) -> Patches:
    """Build a request-free builder with one refresh op."""
    builder = Patches.versioned("v1", echo_of=echo_of)
    builder.refresh(zone="poll-results")
    return builder


class TestSyncStream:
    """A sync source streams a retry hint then one event per envelope."""

    def test_leads_with_retry_then_events(self, request_obj: object) -> None:
        response = PatchEventStream(request_obj, [_patches(), _patches()])
        frames = _consume(response)
        assert frames[0].startswith(b"retry: ")
        assert frames[1].startswith(b"event: next-patches")
        assert frames[2].startswith(b"event: next-patches")
        assert len(frames) == 3

    def test_no_heartbeat_on_sync_source(self, request_obj: object) -> None:
        response = PatchEventStream(request_obj, iter(()))
        frames = _consume(response)
        assert frames == [b"retry: 3000\n\n"]
        assert not any(frame.startswith(b":") for frame in frames)

    def test_sync_source_can_request_a_heartbeat(self, request_obj: object) -> None:
        source: list[Patches | None] = [None, _patches()]
        frames = _consume(PatchEventStream(request_obj, source))
        assert frames[1] == b": heartbeat\n\n"
        assert frames[2].startswith(b"event: next-patches")

    def test_echo_id_rides_the_event(self, request_obj: object) -> None:
        response = PatchEventStream(request_obj, [_patches(echo_of="r1")])
        frames = _consume(response)
        assert b'"request_id":"r1"' in frames[1]

    def test_event_frame_accepts_an_envelope_value(self, request_obj: object) -> None:
        response = PatchEventStream(request_obj, iter(()))
        frame = response._event_frame(Envelope(version="v1"))
        assert frame.startswith(b"event: next-patches")
        assert b'"server_time":' in frame

    @pytest.mark.parametrize(
        "item",
        [b"event: next-patches\ndata: {}\n\n", object()],
        ids=["bytes", "object"],
    )
    def test_a_source_item_that_is_no_patch_is_refused(
        self, request_obj: object, item: object
    ) -> None:
        response = PatchEventStream(request_obj, [item])
        with pytest.raises(TypeError, match="must yield a patch"):
            _consume(response)


def _sessions(alias: str) -> Iterator[Patches]:
    for session in Session.objects.using(alias).order_by("pk").iterator(chunk_size=2):
        yield Patches.versioned("v1").toast(session.session_key)


def _temporary_rows(alias: str) -> Iterator[Patches]:
    with connections[alias].cursor() as cursor:
        cursor.execute("CREATE TEMP TABLE seen (id integer)")
        for number in range(5):
            cursor.execute("INSERT INTO seen VALUES (%s)", [number])
            cursor.execute("SELECT COUNT(*) FROM seen")
            yield Patches.versioned("v1").toast(str(cursor.fetchone()[0]))


async def _afew() -> AsyncIterator[Patches]:
    yield _patches()


class TestDatabaseConnections:
    """A stream gives the connections of its request back before its first frame."""

    def test_an_open_sync_stream_holds_none(
        self, request_obj: object, file_alias: str
    ) -> None:
        assert not Session.objects.using(file_alias).exists()
        for frame in PatchEventStream(request_obj, [_patches()]):
            assert connections[file_alias].connection is None, frame

    @pytest.mark.django_db()
    async def test_a_served_async_stream_frees_the_thread_of_its_view(
        self, file_alias: str
    ) -> None:
        seen: list[tuple[int, bool]] = []

        def note() -> None:
            held = connections[file_alias].connection is not None
            seen.append((threading.get_ident(), held))

        async def source() -> AsyncIterator[Patches]:
            await sync_to_async(note)()
            yield _patches()

        def view(request: HttpRequest) -> PatchEventStream:
            assert not Session.objects.using(file_alias).exists()
            note()
            return PatchEventStream(request, source())

        send = StalledSend(delivered=10)
        with override_settings(ROOT_URLCONF=_urlconf(view)):
            async with asyncio.timeout(5):
                await ASGIHandler()(_SCOPE, _QuietReceive(), send)
        (thread, opened), (streaming, held) = seen
        assert thread == streaming
        assert (opened, held) == (True, False)
        assert send.bodies[1].startswith(b"event: next-patches")

    @pytest.mark.parametrize("source", [_sessions, _temporary_rows])
    def test_a_source_keeps_its_connection_between_its_items(
        self, request_obj: object, file_alias: str, source: Callable[[str], object]
    ) -> None:
        Session.objects.using(file_alias).bulk_create(
            Session(session_key=str(number), expire_date="2030-01-01T00:00:00Z")
            for number in range(5)
        )
        frames = _consume(PatchEventStream(request_obj, source(file_alias)))
        assert len(frames) == 6

    @pytest.mark.django_db()
    def test_a_transaction_of_a_test_outlives_the_stream(
        self, request_obj: object
    ) -> None:
        Session.objects.create(session_key="kept", expire_date="2030-01-01T00:00:00Z")
        _consume(PatchEventStream(request_obj, [_patches()]))
        assert Session.objects.filter(session_key="kept").exists()


class TestPolitenessHeaders:
    """The constructor sets the buffering-proof headers and the content type."""

    def test_headers_and_content_type(self, request_obj: object) -> None:
        response = PatchEventStream(request_obj, iter(()))
        assert response["Content-Type"].startswith("text/event-stream")
        assert response["Cache-Control"] == "no-cache, no-transform"
        assert response["X-Accel-Buffering"] == "no"
        _consume(response)

    def test_a_sync_source_promises_no_heartbeat(self, request_obj: object) -> None:
        assert "X-Next-Heartbeat" not in PatchEventStream(request_obj, iter(()))

    @pytest.mark.parametrize(
        ("seconds", "promised"), [(15, "15"), (0.5, "0.5"), (0, None)]
    )
    def test_an_async_source_promises_its_heartbeat(
        self, async_request_obj: object, seconds: float, promised: str | None
    ) -> None:
        response = PatchEventStream(
            async_request_obj, _afew(), heartbeat_seconds=seconds
        )
        assert response.get("X-Next-Heartbeat") == promised


_NO_SSE_BACKEND = [
    {"BACKEND": "next.partial.JsonPartialProtocolBackend", "OPTIONS": {}}
]


class TestRetryOption:
    """The retry hint reads from the active backend's SSE options."""

    def test_default_retry_in_frame(self, request_obj: object) -> None:
        response = PatchEventStream(request_obj, iter(()))
        frames = _consume(response)
        assert frames[0] == b"retry: 3000\n\n"

    def test_retry_falls_back_without_sse_option(self) -> None:
        with _partial_backend_config(_NO_SSE_BACKEND):
            assert _retry_ms() == 3000

    @pytest.mark.parametrize("value", [0, 1500], ids=["zero", "whole"])
    def test_retry_keeps_a_whole_millisecond_value(
        self, request_obj: object, value: int
    ) -> None:
        backend = [
            {
                "BACKEND": "next.partial.JsonPartialProtocolBackend",
                "OPTIONS": {"SSE": {"RETRY_MS": value}},
            }
        ]
        with _partial_backend_config(backend):
            frames = _consume(PatchEventStream(request_obj, iter(())))
        assert frames[0] == f"retry: {value}\n\n".encode()

    @pytest.mark.parametrize(
        "value",
        ["fast", True, 0.5, 1500.0, -1],
        ids=["non_numeric", "bool", "fraction", "float", "negative"],
    )
    def test_retry_refuses_a_value_that_is_no_interval(self, value: object) -> None:
        backend = [
            {
                "BACKEND": "next.partial.JsonPartialProtocolBackend",
                "OPTIONS": {"SSE": {"RETRY_MS": value}},
            }
        ]
        with (
            _partial_backend_config(backend),
            pytest.raises(ImproperlyConfigured, match=r"\['RETRY_MS'\] must be an int"),
        ):
            _retry_ms()

    def test_a_none_retry_reads_as_the_default(self) -> None:
        backend = [
            {
                "BACKEND": "next.partial.JsonPartialProtocolBackend",
                "OPTIONS": {"SSE": {"RETRY_MS": None}},
            }
        ]
        with _partial_backend_config(backend):
            assert _retry_ms() == 3000

    @pytest.mark.parametrize("sse", ["fast", 3000, ["RETRY_MS"]])
    def test_sse_options_of_no_dict_refuse_the_read(self, sse: object) -> None:
        backend = [
            {
                "BACKEND": "next.partial.JsonPartialProtocolBackend",
                "OPTIONS": {"SSE": sse},
            }
        ]
        with (
            _partial_backend_config(backend),
            pytest.raises(ImproperlyConfigured, match=r"\['SSE'\] must be a dict"),
        ):
            _retry_ms()


def _custom_heartbeat_backend(seconds: object) -> list[dict]:
    """Return a backend config carrying a custom SSE heartbeat value."""
    return [
        {
            "BACKEND": "next.partial.JsonPartialProtocolBackend",
            "OPTIONS": {"SSE": {"HEARTBEAT_SECONDS": seconds}},
        }
    ]


class TestHeartbeatOption:
    """The heartbeat interval reads from the active backend's SSE options."""

    def test_config_value_applied_when_argument_omitted(
        self, request_obj: object
    ) -> None:
        response = PatchEventStream(request_obj, iter(()))
        assert response._heartbeat_seconds == 25.0

    def test_explicit_argument_overrides_config(self, request_obj: object) -> None:
        response = PatchEventStream(request_obj, iter(()), heartbeat_seconds=2)
        assert response._heartbeat_seconds == 2

    def test_zero_argument_overrides_config(self, request_obj: object) -> None:
        response = PatchEventStream(request_obj, iter(()), heartbeat_seconds=0)
        assert response._heartbeat_seconds == 0

    def test_custom_setting_is_picked_up(self, request_obj: object) -> None:
        with _partial_backend_config(_custom_heartbeat_backend(10)):
            response = PatchEventStream(request_obj, iter(()))
            assert response._heartbeat_seconds == 10.0

    def test_falls_back_without_sse_option(self) -> None:
        with _partial_backend_config(_NO_SSE_BACKEND):
            assert sse_heartbeat_seconds() == 25.0

    @pytest.mark.parametrize(
        "seconds", ["nope", True, 0, -1.0], ids=["non_numeric", "bool", "zero", "neg"]
    )
    def test_invalid_heartbeat_value_refuses_the_read(self, seconds: object) -> None:
        with (
            _partial_backend_config(_custom_heartbeat_backend(seconds)),
            pytest.raises(ImproperlyConfigured, match="HEARTBEAT_SECONDS"),
        ):
            sse_heartbeat_seconds()


class TestSignals:
    """The stream announces open on construction and close at exhaustion."""

    def test_open_and_close_fire(self, request_obj: object) -> None:
        with capture_signals(
            sse_stream_opened, sse_stream_closed, where=of_request(request_obj)
        ) as recorder:
            response = PatchEventStream(request_obj, [_patches()])
            assert len(recorder) == 0
            _consume(response)
        assert [event.signal for event in recorder] == [
            sse_stream_opened,
            sse_stream_closed,
        ]
        closed = recorder.first_for(sse_stream_closed).kwargs
        assert closed["envelopes_sent"] == 1
        assert closed["duration_ms"] >= 0

    def test_injected_clock_drives_close_duration(self, request_obj: object) -> None:
        ticks = iter([1.0, 2.5])
        with capture_signals(
            sse_stream_closed, where=of_request(request_obj)
        ) as recorder:
            response = PatchEventStream(
                request_obj, iter(()), clock=lambda: next(ticks)
            )
            _consume(response)
        (closed,) = recorder
        assert closed.kwargs["duration_ms"] == pytest.approx(1500.0)

    def test_close_silent_without_receivers(self, request_obj: object) -> None:
        response = PatchEventStream(request_obj, [_patches()])
        assert _consume(response)[1].startswith(b"event: next-patches")


class _ReleasingSource:
    """Async source whose pull blocks until the test releases each item."""

    def __init__(self, items: list[Patches]) -> None:
        """Hold the items and a gate the test opens per pull."""
        self._items = items
        self.gate = asyncio.Event()

    def __aiter__(self) -> AsyncIterator[Patches]:
        """Return the async iterator over the gated items."""
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[Patches]:
        """Yield each item only after the gate is opened, then re-close it."""
        for item in self._items:
            await self.gate.wait()
            self.gate.clear()
            yield item


async def _drain_until_stop(stream: AsyncIterator[bytes]) -> list[bytes]:
    """Pull frames until the async stream raises StopAsyncIteration."""
    frames: list[bytes] = []
    while True:
        try:
            frames.append(await stream.__anext__())
        except StopAsyncIteration:
            return frames


async def _heartbeat_then_event(request_obj: object) -> list[bytes]:
    """Drain a gated async source under a zero heartbeat, releasing one item."""
    source = _ReleasingSource([_patches()])
    response = PatchEventStream(request_obj, source, heartbeat_seconds=0)
    stream = response.streaming_content
    frames = [await stream.__anext__(), await stream.__anext__()]
    source.gate.set()
    frames.extend(await _drain_until_stop(stream))
    return frames


class TestAsyncHeartbeat:
    """An async source under a zero heartbeat interleaves comment frames."""

    async def test_pending_pull_emits_heartbeat_then_event(
        self, async_request_obj: object
    ) -> None:
        frames = await _heartbeat_then_event(async_request_obj)
        assert frames[0].startswith(b"retry: ")
        assert frames[1] == b": heartbeat\n\n"
        assert frames[2].startswith(b"event: next-patches")

    async def test_async_source_can_request_a_heartbeat(
        self, async_request_obj: object
    ) -> None:
        async def source():
            yield None

        frames = await _aconsume(PatchEventStream(async_request_obj, source()))
        assert frames == [b"retry: 3000\n\n", b": heartbeat\n\n"]

    async def test_async_close_counts_only_events(
        self, async_request_obj: object
    ) -> None:
        with capture_signals(
            sse_stream_closed, where=of_request(async_request_obj)
        ) as recorder:
            await _heartbeat_then_event(async_request_obj)
        (closed,) = recorder
        assert closed.kwargs["envelopes_sent"] == 1


class TestSourceKindDetection:
    """The stream picks the sync or async pipeline by the source kind."""

    def test_sync_iterable_is_not_async(self, request_obj: object) -> None:
        response = PatchEventStream(request_obj, iter([_patches()]))
        assert response.is_async is False
        _consume(response)

    async def test_async_iterable_is_async(self, async_request_obj: object) -> None:
        async def source() -> AsyncIterator[Patches]:
            yield _patches()

        response = PatchEventStream(async_request_obj, source())
        assert response.is_async is True
        await _aconsume(response)


class TestSourceServerKindGuard:
    """A source kind the server kind would buffer is refused at construction."""

    def test_async_source_under_wsgi_raises(self, request_obj: object) -> None:
        async def source() -> AsyncIterator[Patches]:
            yield _patches()

        with pytest.raises(ImproperlyConfigured, match="async source under a WSGI"):
            PatchEventStream(request_obj, source())

    def test_sync_source_under_asgi_raises(self, async_request_obj: object) -> None:
        with pytest.raises(ImproperlyConfigured, match="sync source under an ASGI"):
            PatchEventStream(async_request_obj, [_patches()])


class _FinalizedSource:
    """Async source that records its generator finalization in a flag."""

    def __init__(self) -> None:
        """Start unreleased and unfinalized."""
        self.gate = asyncio.Event()
        self.finalized = False

    def __aiter__(self) -> AsyncIterator[Patches]:
        """Return the async iterator over the gated single item."""
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[Patches]:
        """Block on the gate, marking finalized in the closing finally."""
        try:
            await self.gate.wait()
            yield _patches()
        finally:
            self.finalized = True


async def _disconnect_midpull(async_request_obj: object) -> _FinalizedSource:
    """Drive a stream into a pending pull, then disconnect as Django's handler reads."""
    source = _FinalizedSource()
    response = PatchEventStream(async_request_obj, source, heartbeat_seconds=0)
    async with aclosing(aiter(response)) as stream:
        await anext(stream)
        await anext(stream)
    return source


class _SyncFinalizedSource:
    """Sync source that records its generator finalization in a flag."""

    def __init__(self) -> None:
        """Start unfinalized with a fresh body generator."""
        self.finalized = False
        self._gen = self._iterate()

    def __iter__(self) -> Iterator[Patches]:
        """Return the single body generator."""
        return self._gen

    def _iterate(self) -> Iterator[Patches]:
        """Yield two items, marking finalized in the closing finally."""
        try:
            yield _patches()
            yield _patches()
        finally:
            self.finalized = True

    def close(self) -> None:
        """Close the body generator so the stream can release it."""
        self._gen.close()


class TestSyncSourceCleanup:
    """The sync stream closes its source generator on end or disconnect."""

    def test_exhaustion_closes_the_source(self, request_obj: object) -> None:
        source = _SyncFinalizedSource()
        response = PatchEventStream(request_obj, source)
        _consume(response)
        assert source.finalized is True

    def test_disconnect_closes_the_source(self, request_obj: object) -> None:
        source = _SyncFinalizedSource()
        response = PatchEventStream(request_obj, source)
        stream = response.streaming_content
        next(stream)
        next(stream)
        # a mid-stream disconnect closes the byte generator and then the source
        response._iterator.close()
        assert source.finalized is True


class TestAsyncDisconnectCleanup:
    """A disconnect mid-pull cancels the task and finalizes the source."""

    async def test_pending_pull_is_cleaned_up_on_disconnect(
        self, async_request_obj: object
    ) -> None:
        with capture_signals(
            sse_stream_closed, where=of_request(async_request_obj)
        ) as recorder:
            source = await _disconnect_midpull(async_request_obj)
        assert source.finalized is True
        (closed,) = recorder
        assert closed.kwargs["envelopes_sent"] == 0

    async def test_a_failed_pull_does_not_strand_the_stall_watch(
        self, async_request_obj: object, caplog: pytest.LogCaptureFixture
    ) -> None:
        pull: asyncio.Future[Patches] = asyncio.get_running_loop().create_future()
        pull.set_exception(ConnectionError("broker gone"))
        watch = asyncio.create_task(asyncio.sleep(3600))
        stream = PatchEventStream(async_request_obj, _PlainAsyncSource(0))
        await stream._cleanup_async(_PlainAsyncSource(0), pull, watch)
        assert watch.cancelled() is True
        assert "SSE source failed on disconnect" in caplog.text

    async def test_a_cancel_during_the_wait_still_closes_the_source(
        self, async_request_obj: object
    ) -> None:
        source = _ClosingAsyncSource()
        release = asyncio.Event()

        async def stubborn() -> None:
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                await release.wait()

        pull = asyncio.create_task(stubborn())
        await asyncio.sleep(0)
        stream = PatchEventStream(async_request_obj, _PlainAsyncSource(0))
        cleanup = asyncio.create_task(stream._cleanup_async(source, pull))
        await asyncio.sleep(0)
        cleanup.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cleanup
        release.set()
        await pull
        assert source.closed is True


class _PlainAsyncSource:
    """Async source whose iterator is a plain object, not a generator."""

    def __init__(self, count: int) -> None:
        self.left = count

    def __aiter__(self) -> "_PlainAsyncSource":
        return self

    async def __anext__(self) -> Patches:
        if self.left == 0:
            raise StopAsyncIteration
        self.left -= 1
        return _patches()


class _ClosingAsyncSource(_PlainAsyncSource):
    """Async source that records its close."""

    def __init__(self) -> None:
        super().__init__(0)
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class TestAsyncSourceWithoutAclose:
    """An async iterator that is no generator has nothing to close."""

    async def test_the_stream_ends_and_announces_the_close(
        self, async_request_obj: object
    ) -> None:
        with capture_signals(
            sse_stream_closed, where=of_request(async_request_obj)
        ) as recorder:
            response = PatchEventStream(async_request_obj, _PlainAsyncSource(2))
            frames = await _aconsume(response)
        assert len(frames) == 3
        (closed,) = recorder
        assert closed.kwargs["envelopes_sent"] == 2


class _FailingCloseSource:
    """Sync source whose close fails, as a broken broker connection would."""

    def __iter__(self) -> Iterator[Patches]:
        return iter([_patches()])

    def close(self) -> None:
        msg = "broker gone"
        raise ConnectionError(msg)


class _FailingAcloseSource:
    """Async source whose aclose fails, as a broken broker connection would."""

    def __init__(self) -> None:
        self.left = 1

    def __aiter__(self) -> "_FailingAcloseSource":
        return self

    async def __anext__(self) -> Patches:
        if self.left == 0:
            raise StopAsyncIteration
        self.left -= 1
        return _patches()

    async def aclose(self) -> None:
        msg = "broker gone"
        raise ConnectionError(msg)


class TestCleanupFailure:
    """A failing source cleanup still announces the close and then propagates."""

    def test_sync_close_failure_still_fires_the_close_signal(
        self, request_obj: object
    ) -> None:
        response = PatchEventStream(request_obj, _FailingCloseSource())
        with (
            capture_signals(
                sse_stream_closed, where=of_request(request_obj)
            ) as recorder,
            pytest.raises(ConnectionError, match="broker gone"),
        ):
            _consume(response)
        (closed,) = recorder
        assert closed.kwargs["envelopes_sent"] == 1

    async def test_async_aclose_failure_still_fires_the_close_signal(
        self, async_request_obj: object
    ) -> None:
        response = PatchEventStream(async_request_obj, _FailingAcloseSource())
        with (
            capture_signals(
                sse_stream_closed, where=of_request(async_request_obj)
            ) as recorder,
            pytest.raises(ConnectionError, match="broker gone"),
        ):
            await _aconsume(response)
        (closed,) = recorder
        assert closed.kwargs["envelopes_sent"] == 1


class TestOpenedSignalListeners:
    """The open signal is only built when someone listens."""

    def test_open_signal_is_skipped_without_receivers(
        self, request_obj: object, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sent: list[object] = []
        monkeypatch.setattr(
            sse_stream_opened, "send_robust", lambda **kw: sent.append(kw)
        )
        monkeypatch.setattr(sse_stream_opened, "has_listeners", lambda _s=None: False)
        _consume(PatchEventStream(request_obj, [_patches()]))
        assert sent == []


def _in_event_loop() -> bool:
    """Whether the calling thread runs an event loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


async def _agen() -> AsyncIterator[Patches]:
    yield _patches()


class _ObserverBrokeError(RuntimeError):
    """The failure a receiver raises for the one request it watches."""


def _failing_for(request: object) -> Callable[..., None]:
    """Build a receiver that raises for the stream of `request` alone."""

    def receiver(**kwargs: object) -> None:
        if kwargs["request"] is request:
            raise _ObserverBrokeError(request)

    return receiver


def _broke(caplog: pytest.LogCaptureFixture, request: object) -> int:
    """Count the receiver failures `send_robust` logged for `request`."""
    return sum(
        1
        for record in logged(caplog, "django.dispatch")
        if record.exc_info is not None
        and isinstance(record.exc_info[1], _ObserverBrokeError)
        and record.exc_info[1].args[0] is request
    )


class TestSignalDelivery:
    """Stream signals reach sync receivers off the loop and never break the stream."""

    async def test_async_stream_runs_sync_receivers_off_the_loop(
        self, async_request_obj: object
    ) -> None:
        seen: list[tuple[str, bool]] = []

        def opened(**kwargs: object) -> None:
            if kwargs["request"] is async_request_obj:
                seen.append(("opened", _in_event_loop()))

        def closed(**kwargs: object) -> None:
            if kwargs["request"] is async_request_obj:
                seen.append(("closed", _in_event_loop()))

        sse_stream_opened.connect(opened, weak=False)
        sse_stream_closed.connect(closed, weak=False)
        try:
            await _aconsume(PatchEventStream(async_request_obj, _agen()))
        finally:
            sse_stream_opened.disconnect(opened)
            sse_stream_closed.disconnect(closed)
        assert seen == [("opened", False), ("closed", False)]

    async def test_async_stream_awaits_async_receivers(
        self, async_request_obj: object
    ) -> None:
        heard: list[object] = []

        async def opened(**kwargs: object) -> None:
            if kwargs["request"] is async_request_obj:
                heard.append(("opened", kwargs["request"]))

        async def closed(**kwargs: object) -> None:
            if kwargs["request"] is async_request_obj:
                heard.append(("closed", kwargs["envelopes_sent"]))

        sse_stream_opened.connect(opened, weak=False)
        sse_stream_closed.connect(closed, weak=False)
        try:
            await _aconsume(PatchEventStream(async_request_obj, _agen()))
        finally:
            sse_stream_opened.disconnect(opened)
            sse_stream_closed.disconnect(closed)
        assert heard == [("opened", async_request_obj), ("closed", 1)]

    def test_failing_receiver_leaves_the_sync_stream_whole(
        self, request_obj: object, caplog: pytest.LogCaptureFixture
    ) -> None:
        failing = _failing_for(request_obj)
        sse_stream_opened.connect(failing, weak=False)
        sse_stream_closed.connect(failing, weak=False)
        try:
            frames = _consume(PatchEventStream(request_obj, [_patches()]))
        finally:
            sse_stream_opened.disconnect(failing)
            sse_stream_closed.disconnect(failing)
        assert frames[0] == b"retry: 3000\n\n"
        assert frames[1].startswith(b"event: next-patches")
        assert _broke(caplog, request_obj) == 2

    async def test_failing_receiver_leaves_the_async_stream_whole(
        self, async_request_obj: object, caplog: pytest.LogCaptureFixture
    ) -> None:
        failing = _failing_for(async_request_obj)
        sse_stream_opened.connect(failing, weak=False)
        sse_stream_closed.connect(failing, weak=False)
        try:
            response = PatchEventStream(async_request_obj, _agen())
            frames = await _aconsume(response)
        finally:
            sse_stream_opened.disconnect(failing)
            sse_stream_closed.disconnect(failing)
        assert frames[0] == b"retry: 3000\n\n"
        assert frames[1].startswith(b"event: next-patches")
        assert _broke(caplog, async_request_obj) == 2


class TestTopicFrameMetadata:
    """A topic message carries its epoch into the stream metadata."""

    def test_topic_message_frame_includes_epoch(self, request_obj: object) -> None:
        message = SimpleNamespace(
            envelope=_patches().envelope(), topic="room:1", seq=3, epoch="e9"
        )
        frames = _consume(PatchEventStream(request_obj, [message]))
        assert b'"topic":"room:1","epoch":"e9","seq":3' in frames[1]


class _NumberedStream(PatchEventStream):
    def event_id(self, message) -> str | None:
        return f"{message.epoch}:{message.seq}"


class _TextBackend(JsonPartialProtocolBackend):
    def stream_data(self, envelope: Envelope, meta: StreamMeta) -> str:
        return str(len(envelope.ops))


def _topic_message(epoch: str = "e9") -> SimpleNamespace:
    return SimpleNamespace(
        envelope=_patches().envelope(), topic="room:1", seq=3, epoch=epoch
    )


class TestTopicFrameEventId:
    """The writer prefixes the id its `event_id` hook names to a topic frame."""

    def test_the_default_hook_names_no_id(self, request_obj: object) -> None:
        frames = _consume(PatchEventStream(request_obj, [_topic_message()]))
        assert frames[1].startswith(b"event: next-patches\n")
        assert b"id:" not in frames[1]

    def test_a_named_id_leads_the_frame(self, request_obj: object) -> None:
        frames = _consume(_NumberedStream(request_obj, [_topic_message(), _patches()]))
        assert frames[1].startswith(b"id: e9:3\nevent: next-patches\n")
        assert b"id:" not in frames[2]

    @pytest.mark.parametrize("epoch", ["e9\nevent: x", "e9\r", "e9\0"])
    def test_an_id_that_would_break_the_framing_is_dropped(
        self, request_obj: object, epoch: str
    ) -> None:
        frames = _consume(_NumberedStream(request_obj, [_topic_message(epoch)]))
        assert frames[1].startswith(b"event: next-patches\n")

    def test_a_custom_protocol_backend_keeps_the_id(self, request_obj: object) -> None:
        backend = {"BACKEND": "tests.partial.test_sse._TextBackend", "OPTIONS": {}}
        with _partial_backend_config([backend]):
            frames = _consume(_NumberedStream(request_obj, [_topic_message()]))
        assert frames[1] == b"id: e9:3\nevent: next-patches\ndata: 1\n\n"


class TestEndFrame:
    """The terminal frame is a control frame and never counts as an envelope."""

    def test_end_frame_is_written_and_not_counted(self, request_obj: object) -> None:
        source = [_patches(), StreamEnd("auth")]
        with capture_signals(
            sse_stream_closed, where=of_request(request_obj)
        ) as recorder:
            frames = _consume(PatchEventStream(request_obj, source))
        assert frames[-1] == b'event: next-end\ndata: {"code":"auth"}\n\n'
        (closed,) = recorder
        assert closed.kwargs["envelopes_sent"] == 1


class _EndlessSource:
    """Async source that yields one item, then waits for good until it is closed."""

    def __init__(self) -> None:
        """Start unfinalized."""
        self.finalized = False

    def __aiter__(self) -> AsyncIterator[Patches]:
        """Return the async iterator over the one item and the endless wait."""
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[Patches]:
        """Yield one item, block forever, and mark finalized in the closing finally."""
        try:
            yield _patches()
            await asyncio.Event().wait()
        finally:
            self.finalized = True


class _FailingCloseEndlessSource(_EndlessSource):
    """Endless source whose close fails while a client is stalled."""

    async def _iterate(self) -> AsyncIterator[Patches]:
        """Yield one patch, then raise while the stream is being closed."""
        try:
            yield _patches()
            await asyncio.Event().wait()
        finally:
            self.finalized = True
            msg = "broker gone"
            raise ConnectionError(msg)


async def test_an_async_stream_counts_no_control_frame(
    async_request_obj: object,
) -> None:
    async def source() -> AsyncIterator[object]:
        yield _patches()
        yield StreamEnd("auth")

    with capture_signals(
        sse_stream_closed, where=of_request(async_request_obj)
    ) as recorder:
        await _aconsume(PatchEventStream(async_request_obj, source()))
    (closed,) = recorder
    assert closed.kwargs["envelopes_sent"] == 1


@pytest.mark.django_db()
class TestStalledWriter:
    """A client that stops reading is dropped once a write blocks past a heartbeat."""

    async def test_a_blocked_send_drops_the_stream_and_closes_the_source(
        self, async_request_obj: object
    ) -> None:
        source = _EndlessSource()
        send = StalledSend(delivered=1)
        response = PatchEventStream(async_request_obj, source, heartbeat_seconds=0.01)

        with capture_signals(
            sse_stream_closed,
            request_finished,
            where=of_response(response, async_request_obj),
        ) as recorder:
            task = await serve_stream(response, send)
        assert task.cancelled()
        assert send.blocked.is_set()
        assert send.bodies == [b"retry: 3000\n\n"]
        assert source.finalized
        (closed,) = recorder.events_for(sse_stream_closed)
        assert closed.kwargs["envelopes_sent"] == 1
        assert len(recorder.events_for(request_finished)) == 1

    async def test_a_failing_source_close_still_cancels_a_blocked_send(
        self, async_request_obj: object, caplog: pytest.LogCaptureFixture
    ) -> None:
        source = _FailingCloseEndlessSource()
        send = StalledSend(delivered=1)
        response = PatchEventStream(async_request_obj, source, heartbeat_seconds=0.01)

        with capture_signals(request_finished, where=of_response(response)) as recorder:
            task = await serve_stream(response, send)
        assert task.cancelled()
        assert send.blocked.is_set()
        assert source.finalized
        assert len(recorder) == 1
        assert "SSE source failed on disconnect" in caplog.text

    async def test_a_reading_client_outlives_many_heartbeats(
        self, async_request_obj: object
    ) -> None:
        send = StalledSend(delivered=10**6)

        async def source() -> AsyncIterator[Patches]:
            await send.received(6)
            yield _patches()

        response = PatchEventStream(
            async_request_obj, source(), heartbeat_seconds=0.005
        )
        task = await serve_stream(response, send)
        assert not task.cancelled()
        assert task.result() is None
        assert send.bodies[1:6] == [b": heartbeat\n\n"] * 5
        assert send.bodies[6].startswith(b"event: next-patches")

    async def test_a_second_close_is_a_no_op(self, async_request_obj: object) -> None:
        response = PatchEventStream(async_request_obj, _EndlessSource())
        with capture_signals(request_finished, where=of_response(response)) as recorder:
            await sync_to_async(response.close)()
            await sync_to_async(response.close)()
        assert len(recorder) == 1


class _StalledStream(PatchEventStream):
    """The stream the stalled view serves, the sender of its close signal alone."""


class _StalledHandler(ASGIHandler):
    """The handler serving the stalled view, the sender of its `request_finished`."""


def _urlconf(view: Callable[..., object]) -> ModuleType:
    """Build a urlconf that serves `view` alone."""
    urlconf = ModuleType("sse_urls")
    vars(urlconf)["urlpatterns"] = [path("stream/", view)]
    return urlconf


def _stalled_urlconf(source: _EndlessSource) -> ModuleType:
    """Build a urlconf whose one view streams `source` under a short heartbeat."""

    async def view(request: HttpRequest) -> PatchEventStream:
        return _StalledStream(request, source, heartbeat_seconds=0.01)

    return _urlconf(view)


_SCOPE = {
    "type": "http",
    "asgi": {"version": "3.0"},
    "http_version": "1.1",
    "method": "GET",
    "scheme": "http",
    "path": "/stream/",
    "raw_path": b"/stream/",
    "query_string": b"",
    "root_path": "",
    "headers": [(b"host", b"testserver")],
    "client": ("127.0.0.1", 50000),
    "server": ("testserver", 80),
}


class _QuietReceive:
    """ASGI `receive` that hands over an empty body, then never reports a disconnect."""

    def __init__(self) -> None:
        """Start with the request body still to deliver."""
        self.delivered = False

    async def __call__(self) -> MutableMapping[str, object]:
        """Return the empty request body once, then wait for good."""
        if not self.delivered:
            self.delivered = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}


@pytest.mark.django_db()
class TestStalledWriterUnderTheHandler:
    """Django's ASGI handler finalises a dropped stream exactly once."""

    async def test_a_stalled_client_fires_request_finished_once(self) -> None:
        source = _EndlessSource()
        send = StalledSend(delivered=1)
        with (
            override_settings(ROOT_URLCONF=_stalled_urlconf(source)),
            capture_signals(
                request_finished,
                sse_stream_closed,
                where=lambda event: event.sender in {_StalledHandler, _StalledStream},
            ) as recorder,
        ):
            task = asyncio.create_task(_StalledHandler()(_SCOPE, _QuietReceive(), send))
            async with asyncio.timeout(5):
                await asyncio.wait({task})
        assert task.cancelled() is _CANCEL_ESCAPES_HANDLER
        assert send.bodies == [b"retry: 3000\n\n"]
        assert source.finalized
        assert len(recorder.events_for(request_finished)) == 1
        assert len(recorder.events_for(sse_stream_closed)) == 1
