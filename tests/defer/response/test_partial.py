import asyncio
import json
import zlib
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import aclosing
from dataclasses import replace
from typing import override
from unittest import mock

import pytest
from asgiref.sync import sync_to_async
from django.contrib.sessions.models import Session
from django.core.signals import request_finished
from django.db import connections
from django.http import HttpRequest
from django.test import RequestFactory

from next.boundaries.failures import ErrorKind
from next.compression.manager import OPT_OUT
from next.defer import PartialStream, page_stream_closed, page_stream_opened
from next.defer.assembly.jobs import StreamSource
from next.defer.coordinator import Finish, Machine, Totals
from next.defer.ledger import ResponseJobs
from next.defer.markers import Delta, Job, Piece, Rendered
from next.defer.policy import StreamSlot, StreamSlots, open_streams
from next.defer.response import Payloads, StreamGrant, errored, shell, wrappers
from next.defer.response.lifetime import Lifetime
from next.defer.response.partial import CACHE_CONTROL, CONTENT_TYPE
from next.diagnostics import reset_failure_logs
from next.partial.backends import JsonPartialProtocolBackend
from next.partial.envelope import Envelope, Patch
from next.partial.sse import sse_heartbeat_seconds
from next.testing import capture_signals, of_request, override_next_settings, sse_events
from tests.support.boundaries import make_call, make_job, open_session
from tests.support.connections import Connection, fake_thread_connections
from tests.support.logs import count_logged, logged
from tests.support.sse import of_response
from tests.support.waits import until_loop


_MACHINERY = "machinery"

pytestmark = pytest.mark.django_db


class _Batches:
    """The batches a test lists, failing after the last one when asked to.

    `failed` stands for a failed coordinator owing `owed`, `None` failing to render it.
    """

    def __init__(
        self, *batches: tuple[Piece, ...], fail: bool = False, failed: bool = False
    ) -> None:
        self.batches = batches
        self.fail = fail
        self.failed = failed
        self.owed: tuple[Piece, ...] | None = ()
        self.closed = False
        self.kinds: list[ErrorKind] = []
        self.idle: float | None = None
        self.finish: Finish | None = Finish(
            aborted=False, cut=False, totals=Totals(late=1, shed=2)
        )
        self.pinned: str | None = None

    def pinning_rule(self) -> str | None:
        return self.pinned

    def unsettled(self, kind: ErrorKind) -> tuple[Piece, ...]:
        self.kinds.append(kind)
        if self.owed is None:
            raise RuntimeError(_MACHINERY)
        return self.owed

    def run(
        self, *, idle: float | None = None
    ) -> Generator[tuple[Piece, ...], None, None]:
        self.idle = idle
        try:
            yield from self.batches
            if self.fail:
                raise RuntimeError(_MACHINERY)
        finally:
            self.closed = True

    async def arun(self) -> AsyncGenerator[tuple[Piece, ...], None]:
        try:
            for batch in self.batches:
                await asyncio.sleep(0)
                yield batch
            if self.fail:
                raise RuntimeError(_MACHINERY)
        finally:
            self.closed = True


type _Held = dict[str, tuple[str | None, str]]


def _failed(error: ErrorKind) -> Rendered:
    return Rendered("<p>failed</p>", Delta(), kind=error)


def _queued(session: ResponseJobs, key: str) -> Job:
    """Queue a job of `key` that renders ready content, failing to its error UI."""
    job = make_job(session, "<p>ok</p>", key=key, error_ui=_failed)
    session.queue(job)
    return job


def _piece(kind: ErrorKind | None = None) -> tuple[Piece, _Held]:
    """Return one settled piece and the loading wrapper the envelope carried."""
    session = open_session()
    job = make_job(session, "", error_ui=_failed)
    html = shell(job.id, make_call("div", "k"), "<p>wait</p>")
    rendered = Rendered("<p>ok</p>" if kind is None else "", Delta(), kind=kind)
    return Piece(job, rendered), wrappers(html, session.response_id)


class _Flaky(Payloads):
    """Payloads whose first `fails` mappings raise, as a frame that cannot be built."""

    def __init__(self, request: HttpRequest, held: _Held, fails: int) -> None:
        super().__init__(request, shell=held, collector=None)
        self.fails = fails

    @override
    def payload(self, piece: Piece) -> dict[str, object]:
        if self.fails:
            self.fails -= 1
            raise RuntimeError(_MACHINERY)
        return super().payload(piece)


@pytest.fixture()
def make_stream(rf: RequestFactory) -> Callable[..., tuple[PartialStream, _Batches]]:
    """Build a partial stream over the batches given, with the source that feeds it."""

    def build(
        *batches: tuple[Piece, ...],
        held: _Held | None = None,
        fail: bool = False,
        failed: bool = False,
        fails: int = 0,
        envelope: Envelope | None = None,
        request: HttpRequest | None = None,
        compress: bool = True,
        slot: StreamSlot | None = None,
    ) -> tuple[PartialStream, _Batches]:
        asked = rf.get("/") if request is None else request
        source = _Batches(*batches, fail=fail, failed=failed)
        stream = PartialStream(
            asked,
            envelope or Envelope("v", (Patch("morph", {"zone": "z"}, "<p>wait</p>"),)),
            source,
            _Flaky(asked, held or {}, fails),
            grant=StreamGrant(slot, reason="partial-stream"),
            compress=compress,
        )
        return stream, source

    return build


def _decoded(writes: list[bytes]) -> list[tuple[str, dict[str, object]]]:
    body = b"".join(writes).decode()
    return [(event.event, json.loads(event.data)) for event in sse_events(body)[0]]


class TestPartialStream:
    """The body writes the hello and the envelope, a patch per boundary, then the end."""

    def test_the_headers_mark_a_private_event_stream(self, make_stream) -> None:
        stream, _ = make_stream()
        stream.close()
        assert stream["Content-Type"] == CONTENT_TYPE
        assert stream["Cache-Control"] == CACHE_CONTROL
        assert CACHE_CONTROL == "private, no-cache, no-store, no-transform"
        assert stream["X-Accel-Buffering"] == "no"
        assert {"Accept", "Accept-Encoding", "X-Next-Request"} <= {
            name.strip() for name in stream["Vary"].split(",")
        }
        assert not stream.has_header("Content-Length")

    @pytest.mark.parametrize("pinned", [None, "sqlite"])
    def test_an_answer_keeps_a_persistent_or_a_needed_connection_while_its_jobs_run(
        self, make_stream, file_alias: str, pinned: str | None
    ) -> None:
        stream, source = make_stream(())
        source.pinned = pinned
        assert not Session.objects.using(file_alias).exists()
        held = connections[file_alias]
        opened, kept = held.connection, held.settings_dict["CONN_MAX_AGE"] is None
        writes = iter(stream)
        next(writes)
        assert held.connection is (opened if kept or pinned else None)
        assert list(writes)
        assert held.connection is (opened if kept else None)
        stream.close()

    def test_a_connection_check_that_fails_leaves_the_answer_whole(
        self, make_stream, monkeypatch
    ) -> None:
        connection = Connection(error=RuntimeError(_MACHINERY))
        fake_thread_connections(monkeypatch).hold(connection)
        piece, held = _piece()
        stream, _ = make_stream((piece,), held=held)
        names = [name for name, _ in _decoded(list(stream))]
        stream.close()
        assert connection.refreshed == 2
        assert names == ["hello", "patch", "patch", "end"]

    @pytest.mark.parametrize("pinned", [None, "sqlite"])
    async def test_an_async_answer_keeps_a_persistent_or_a_needed_connection(
        self, make_stream, async_rf, file_alias: str, pinned: str | None
    ) -> None:
        stream, source = make_stream((), request=async_rf.get("/"))
        source.pinned = pinned
        assert not await sync_to_async(Session.objects.using(file_alias).exists)()
        held = await sync_to_async(lambda: connections[file_alias])()
        opened, kept = held.connection, held.settings_dict["CONN_MAX_AGE"] is None
        async with aclosing(aiter(stream)) as writes:
            await anext(writes)
            assert held.connection is (opened if kept or pinned else None)
            assert [write async for write in writes]
        assert held.connection is (opened if kept else None)
        await sync_to_async(stream.close)()

    def test_the_frames_follow_the_batches(self, make_stream, rf) -> None:
        piece, held = _piece()
        request = rf.get("/")
        stream, source = make_stream((piece,), held=held, request=request)
        with capture_signals(page_stream_closed, where=of_request(request)) as recorder:
            writes = list(stream)
            stream.close()
        assert len(writes[0]) == 1024
        assert writes[0].startswith(
            b'event: hello\ndata: {"protocol":2,"streamed":true}'
        )
        assert b"retry:" not in b"".join(writes)
        assert b"\nid:" not in b"".join(writes)
        events = _decoded(writes)
        assert [name for name, _ in events] == ["hello", "patch", "patch", "end"]
        assert set(events[1][1]) == {"e"}
        assert events[2][1]["z"] == piece.id
        assert events[2][1]["s"] == "ready"
        assert events[-1][1] == {"code": "complete"}
        assert source.closed is True
        (event,) = recorder.events
        assert event.kwargs["partial"] is True
        assert event.kwargs["aborted"] is False
        assert (event.kwargs["sent"], event.kwargs["late"]) == (1, 1)

    def test_an_idle_batch_writes_a_heartbeat(self, make_stream) -> None:
        piece, held = _piece()
        stream, source = make_stream((), (piece,), held=held)
        writes = list(stream)
        stream.close()
        assert writes[1] == b": ping\n\n"
        assert source.idle == sse_heartbeat_seconds()
        assert [name for name, _ in _decoded(writes)] == [
            "hello",
            "patch",
            "patch",
            "end",
        ]

    def test_a_long_envelope_is_not_padded(self, make_stream) -> None:
        envelope = Envelope("v", (Patch("morph", {"zone": "z"}, "x" * 2000),))
        stream, _ = make_stream(envelope=envelope)
        first = next(iter(stream))
        stream.close()
        assert not first.endswith(b"  \n\n")
        assert first.endswith(b"}\n\n")

    def test_a_machinery_failure_ends_with_error(
        self, make_stream, caplog: pytest.LogCaptureFixture
    ) -> None:
        stream, _ = make_stream(fail=True)
        with caplog.at_level("ERROR", logger="next.defer"):
            writes = list(stream)
        assert _decoded(writes)[-1] == ("end", {"code": "error"})
        assert count_logged(caplog, "next.defer", "The stream of a page failed") == 1

    def test_a_coordinator_failure_settles_the_rest_before_the_end(
        self, make_stream, rf
    ) -> None:
        ready, held = _piece()
        lost, lost_held = _piece()
        request = rf.get("/")
        stream, source = make_stream(
            (ready,), held={**held, **lost_held}, failed=True, request=request
        )
        source.owed = (errored(lost),)
        with capture_signals(page_stream_closed, where=of_request(request)) as recorder:
            writes = list(stream)
            stream.close()
        events = _decoded(writes)
        assert [name for name, _ in events] == [
            "hello",
            "patch",
            "patch",
            "patch",
            "end",
        ]
        assert (events[2][1]["z"], events[2][1]["s"]) == (ready.id, "ready")
        settled = events[3][1]
        assert (settled["z"], settled["s"], settled["k"]) == (lost.id, "error", "error")
        assert "<p>failed</p>" in json.dumps(settled["e"])
        assert events[-1] == ("end", {"code": "error"})
        assert writes[-1].startswith(b"event: patch")
        (event,) = recorder.events
        assert (event.kwargs["sent"], event.kwargs["failed"]) == (2, 1)
        assert event.kwargs["aborted"] is False

    def test_owed_frames_that_fail_still_end_the_stream(
        self, make_stream, caplog: pytest.LogCaptureFixture
    ) -> None:
        stream, source = make_stream(failed=True)
        source.owed = None
        with caplog.at_level("ERROR", logger="next.defer"):
            events = _decoded(list(stream))
        assert [name for name, _ in events] == ["hello", "patch", "end"]
        assert events[-1] == ("end", {"code": "error"})
        assert count_logged(caplog, "next.defer", "The stream of a page failed") == 1

    def test_a_frame_that_fails_settles_its_boundary_as_an_error(
        self, make_stream, caplog: pytest.LogCaptureFixture
    ) -> None:
        piece, held = _piece()
        stream, _ = make_stream((piece,), held=held, fails=1)
        with caplog.at_level("ERROR", logger="next.defer"):
            events = _decoded(list(stream))
        settled = events[2][1]
        assert (settled["z"], settled["s"], settled["k"]) == (
            piece.id,
            "error",
            "error",
        )
        assert "<p>failed</p>" in json.dumps(settled["e"])
        assert events[-1] == ("end", {"code": "error"})
        assert count_logged(caplog, "next.defer", "A frame of a stream failed") == 1

    def test_a_second_failure_is_contained_without_a_second_log(
        self, make_stream, caplog: pytest.LogCaptureFixture
    ) -> None:
        piece, held = _piece()
        stream, source = make_stream((piece,), held=held, fails=1)
        source.owed = None
        with caplog.at_level("ERROR", logger="next.defer"):
            events = _decoded(list(stream))
        assert [name for name, _ in events] == ["hello", "patch", "patch", "end"]
        assert events[-1] == ("end", {"code": "error"})
        assert len(logged(caplog, "next.defer")) == 1

    def test_an_error_frame_that_fails_too_ends_the_stream(self, make_stream) -> None:
        piece, held = _piece()
        stream, source = make_stream((piece,), (piece,), held=held, fails=2)
        events = _decoded(list(stream))
        assert [name for name, _ in events] == ["hello", "patch", "end"]
        assert events[-1] == ("end", {"code": "error"})
        assert source.closed is True

    def test_an_opening_no_byte_spells_raises_before_any_header(
        self, make_stream
    ) -> None:
        envelope = Envelope("v", (Patch("morph", {"zone": "z"}, "x\ud800y"),))
        before = open_streams.open
        with pytest.raises(UnicodeEncodeError):
            make_stream(envelope=envelope)
        assert open_streams.open == before

    def test_the_stream_serialises_as_the_json_envelope_does(self, make_stream) -> None:
        envelope = Envelope("v", (Patch("morph", {"zone": "z"}, "jos\u00e9 \u2028"),))
        stream, _ = make_stream(envelope=envelope)
        first = next(iter(stream))
        stream.close()
        body = JsonPartialProtocolBackend().serialize_envelope(envelope)
        assert b'"e":' + body + b"}" in first

    def test_a_coded_stream_still_marks_itself_no_transform(
        self, make_stream, rf
    ) -> None:
        piece, held = _piece()
        request = rf.get("/", HTTP_ACCEPT_ENCODING="gzip")
        stream, _ = make_stream((piece,), held=held, request=request)
        assert stream["Content-Encoding"] == "gzip"
        assert "no-transform" in stream["Cache-Control"]
        writes = list(stream)
        stream.close()
        assert _decoded([zlib.decompress(b"".join(writes), 31)])[-1] == (
            "end",
            {"code": "complete"},
        )

    def test_a_real_coordinator_whose_machine_fails_settles_every_boundary(
        self, rf, caplog: pytest.LogCaptureFixture
    ) -> None:
        session = open_session()
        jobs = [_queued(session, key) for key in ("first", "second")]
        held = wrappers(
            "".join(
                shell(job.id, make_call("div", job.key), "<p>wait</p>") for job in jobs
            ),
            session.response_id,
        )
        request = rf.get("/")
        broken = mock.patch.object(Machine, "finished", side_effect=RuntimeError("x"))
        with broken, caplog.at_level("ERROR", logger="next.defer"):
            source = StreamSource(session, request)
            stream = PartialStream(
                request,
                Envelope("v", (Patch("morph", {"zone": "z"}, "<p>wait</p>"),)),
                source,
                Payloads(request, shell=held, collector=None),
            )
            events = _decoded(list(stream))
            stream.close()
        settled = [(data["z"], data["s"], data["k"]) for _, data in events[2:-1]]
        assert settled == [(job.id, "error", "error") for job in jobs]
        assert events[-1] == ("end", {"code": "error"})
        assert source.failed is True
        assert count_logged(caplog, "next.defer", "The driver of a response's") == 1

    def test_a_timeout_past_the_deadline_ends_with_deadline(self, make_stream) -> None:
        piece, held = _piece(ErrorKind.TIMEOUT)
        stream, source = make_stream((piece,), held=held)
        source.finish = replace(source.finish, expired=True)
        events = _decoded(list(stream))
        assert (events[2][1]["s"], events[2][1]["k"]) == ("error", "timeout")
        assert events[-1] == ("end", {"code": "deadline"})

    def test_a_timeout_before_the_deadline_still_completes(self, make_stream) -> None:
        piece, held = _piece(ErrorKind.TIMEOUT)
        stream, _ = make_stream((piece,), held=held)
        assert _decoded(list(stream))[-1] == ("end", {"code": "complete"})

    def test_an_unread_stream_closed_frees_its_slot_unannounced(
        self, make_stream, rf
    ) -> None:
        before = open_streams.open
        request = rf.get("/")
        stream, _ = make_stream(request=request, slot=open_streams.acquire(100))
        assert open_streams.open == before + 1
        with capture_signals(
            page_stream_opened, page_stream_closed, where=of_request(request)
        ) as recorder:
            stream.close()
            stream.close()
        assert open_streams.open == before
        assert recorder.events == []

    def test_the_opening_is_announced_as_the_body_starts(self, make_stream, rf) -> None:
        piece, held = _piece()
        request = rf.get("/")
        stream, source = make_stream((piece,), held=held, request=request)
        source.pinned = "atomic"
        with capture_signals(
            page_stream_opened, page_stream_closed, where=of_request(request)
        ) as recorder:
            assert recorder.events == []
            list(stream)
            stream.close()
        opened, closed = recorder.events
        assert opened.signal is page_stream_opened
        assert opened.kwargs["request_lane"] == "atomic"
        assert opened.kwargs["reason"] == "partial-stream"
        assert opened.kwargs["partial"] is True
        assert closed.kwargs["aborted"] is False

    def test_closing_mid_stream_frees_the_slot_once(self, make_stream, rf) -> None:
        piece, held = _piece()
        before = open_streams.open
        request = rf.get("/")
        stream, _ = make_stream(
            (piece,), held=held, request=request, slot=open_streams.acquire(100)
        )
        with capture_signals(page_stream_closed, where=of_request(request)) as recorder:
            iterator = iter(stream)
            next(iterator)
            during = open_streams.open
            stream.close()
        assert during == before + 1
        assert open_streams.open == before
        assert [event.kwargs["aborted"] for event in recorder.events] == [True]

    def test_a_page_opting_out_keeps_the_stream_plain(self, make_stream, rf) -> None:
        request = rf.get("/", HTTP_ACCEPT_ENCODING="gzip")
        stream, _ = make_stream(request=request, compress=False)
        stream.close()
        assert not stream.has_header("Content-Encoding")
        assert getattr(stream, OPT_OUT) is False


class TestAsyncPartialStream:
    """Under ASGI the body runs on the server loop with the same frames."""

    async def test_the_frames_follow_the_batches(
        self, async_rf, make_stream, rf
    ) -> None:
        piece, held = _piece()
        stream, _ = make_stream((piece,), held=held, request=async_rf.get("/"))
        writes = [part async for part in stream]
        await sync_to_async(stream.close)()
        assert stream.is_async is True
        assert [name for name, _ in _decoded(writes)] == [
            "hello",
            "patch",
            "patch",
            "end",
        ]

    async def test_a_suspended_body_closes_on_the_loop(
        self, async_rf, make_stream, rf
    ) -> None:
        piece, held = _piece()
        before = open_streams.open
        request = async_rf.get("/")
        with capture_signals(page_stream_closed, where=of_request(request)) as recorder:
            stream, source = make_stream(
                (piece,), held=held, request=request, slot=open_streams.acquire(100)
            )
            body = stream.__aiter__()
            await anext(body)
            await anext(body)
            during = open_streams.open
            await sync_to_async(stream.close)()
            # The close queues the body for the next loop turn, which a hop that
            # ended before its future was chained returns without taking.
            await asyncio.sleep(0)
            async with asyncio.timeout(5):
                others = asyncio.all_tasks() - {asyncio.current_task()}
                outcomes = await asyncio.gather(*others, return_exceptions=True)
        failures = [error for error in outcomes if isinstance(error, Exception)]
        if failures:
            msg = "a task closing the stream failed"
            raise ExceptionGroup(msg, failures)
        assert source.closed is True
        assert during == before + 1
        assert open_streams.open == before
        assert [event.kwargs["aborted"] for event in recorder.events] == [True]

    async def test_a_reader_that_stops_ends_the_stream_before_the_response_closes(
        self, async_rf, make_stream, rf
    ) -> None:
        piece, held = _piece()
        request = async_rf.get("/")
        stream, _ = make_stream((piece,), held=held, request=request)
        with capture_signals(
            page_stream_closed, request_finished, where=of_response(stream, request)
        ) as recorder:
            async with aclosing(aiter(stream)) as parts:
                await anext(parts)
            await sync_to_async(stream.close)()
        assert [event.signal for event in recorder.events] == [
            page_stream_closed,
            request_finished,
        ]
        assert recorder.events[0].kwargs["aborted"] is True

    async def test_a_close_its_reader_got_ahead_of_leaves_the_end_to_the_reader(
        self, async_rf, make_stream, rf
    ) -> None:
        piece, held = _piece()
        request = async_rf.get("/")
        with capture_signals(page_stream_closed, where=of_request(request)) as recorder:
            stream, _ = make_stream((piece,), held=held, request=request)
            parts = aiter(stream)
            await anext(parts)
            stream.close()
            await parts.aclose()
            await asyncio.sleep(0)
        assert [event.kwargs["aborted"] for event in recorder.events] == [True]

    def test_a_closed_loop_leaves_the_close_to_the_caller(self, async_rf) -> None:
        life = Lifetime(
            async_rf.get("/"), _Batches(), StreamGrant(), sender=PartialStream
        )

        async def body() -> AsyncGenerator[bytes, None]:
            yield b"part"

        suspended = body()

        async def begin() -> None:
            life.bind()
            await anext(suspended)

        loop = asyncio.new_event_loop()
        loop.run_until_complete(begin())
        loop.close()
        handed = life.close_later(suspended)
        asyncio.run(suspended.aclose())
        assert handed is False

    async def test_a_body_its_reader_resumed_is_left_to_the_reader(
        self, async_rf
    ) -> None:
        life = Lifetime(
            async_rf.get("/"), _Batches(), StreamGrant(), sender=PartialStream
        )
        life.bind()
        gate = asyncio.Event()

        async def body() -> AsyncGenerator[bytes, None]:
            yield b"first"
            await gate.wait()
            yield b"second"

        async with aclosing(body()) as parts:
            await anext(parts)
            reading = asyncio.ensure_future(anext(parts))
            await asyncio.sleep(0)
            handed = life.close_later(parts)
            await life.spawn(parts)
            gate.set()
            assert await reading == b"second"
        assert handed is False
        assert not life.broken

    async def test_a_failure_settles_on_the_request_thread(
        self, async_rf, make_stream, rf
    ) -> None:
        piece, held = _piece()
        lost, lost_held = _piece()
        stream, source = make_stream(
            (piece,),
            held={**held, **lost_held},
            failed=True,
            fails=1,
            request=async_rf.get("/"),
        )
        source.owed = (errored(lost),)
        events = _decoded([part async for part in stream])
        assert [(data.get("z"), data.get("s")) for _, data in events[2:4]] == [
            (piece.id, "error"),
            (lost.id, "error"),
        ]
        assert events[-1] == ("end", {"code": "error"})

    async def test_a_negotiated_coding_compresses_each_write(
        self, async_rf, make_stream, rf
    ) -> None:
        piece, held = _piece()
        request = async_rf.get("/", headers={"Accept-Encoding": "gzip"})
        stream, _ = make_stream((piece,), held=held, request=request)
        writes = [part async for part in stream]
        assert stream["Content-Encoding"] == "gzip"
        assert writes[0][:2] == b"\x1f\x8b"


class TestPartialWriteTimeout:
    """A partial stream under ASGI also ends once its client takes no write."""

    async def test_a_stalled_client_frees_the_slot_and_the_jobs(
        self, async_rf, make_stream, rf, caplog: pytest.LogCaptureFixture
    ) -> None:
        reset_failure_logs()
        piece, held = _piece()
        slots = StreamSlots()
        with (
            override_next_settings(DEFER={"WRITE_TIMEOUT": 0.05}),
            caplog.at_level("WARNING", logger="next.defer"),
        ):
            stream, source = make_stream(
                (piece,), held=held, request=async_rf.get("/"), slot=slots.acquire(1)
            )
            body = stream.__aiter__()
            await anext(body)
            await anext(body)
            await until_loop(lambda: slots.open == 0)
            during = (slots.open, source.closed)
            rest = [part async for part in body]
            await sync_to_async(stream.close)()
        assert (*during, rest) == (0, True, [])
        assert "WRITE_TIMEOUT" in caplog.text
