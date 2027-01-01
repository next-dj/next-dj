"""SSE bridge streaming patch envelopes over the page render escape hatch."""

import asyncio
import logging
import math
import time
from abc import abstractmethod
from collections.abc import AsyncIterable
from typing import TYPE_CHECKING, Any, ClassVar, Final, TypeGuard, cast, override

from asgiref.sync import sync_to_async
from django.core.exceptions import ImproperlyConfigured
from django.core.handlers.asgi import ASGIRequest

from next.bridge.hops import sensitive_context
from next.conf.merge import FROZEN_DEFAULTS
from next.conf.shapes import positive_number, require
from next.connections import return_connections
from next.streams import OwnedStreamingResponse
from next.wire import STREAM_HEARTBEAT

from .envelope import Envelope
from .headers import set_partial_vary
from .manager import partial_backend_manager
from .signals import sse_stream_closed, sse_stream_opened
from .stream import (
    StreamControl,
    StreamEnd,
    StreamHello,
    StreamMeta,
    StreamRetry,
    StreamSkip,
)


if TYPE_CHECKING:
    from collections.abc import (
        AsyncGenerator,
        AsyncIterator,
        Awaitable,
        Callable,
        Iterable,
        Iterator,
    )
    from typing import Protocol

    from django.http import HttpRequest

    from .backends import PartialProtocolBackend
    from .patches import Patches
    from .stream import StreamPosition

    class _TopicMessage(Protocol):
        @property
        def envelope(self) -> Envelope: ...

        @property
        def topic(self) -> str: ...

        @property
        def seq(self) -> int: ...

        @property
        def epoch(self) -> str: ...

    type ControlFrame = StreamHello | StreamSkip | StreamEnd | StreamRetry
    type EventItem = Patches | Envelope | _TopicMessage | ControlFrame


_EVENT_STREAM = "text/event-stream"
_CACHE_CONTROL = "no-cache, no-transform"
_ACCEL_BUFFERING = "X-Accel-Buffering"
_HEARTBEAT_FRAME: Final = b": heartbeat\n\n"
RETRY_OPTION = "RETRY_MS"
HEARTBEAT_OPTION = "HEARTBEAT_SECONDS"
SSE_OPTION = "SSE"
_SSE_DEFAULTS = FROZEN_DEFAULTS["PARTIAL_BACKENDS"][0]["OPTIONS"][SSE_OPTION]
_DEFAULT_RETRY_MS: int = _SSE_DEFAULTS[RETRY_OPTION]
_DEFAULT_HEARTBEAT_SECONDS = float(_SSE_DEFAULTS[HEARTBEAT_OPTION])
_UNSAFE_ID = frozenset("\r\n\0")

logger = logging.getLogger(__name__)


class _Stall:
    """Track the frame a consumer is writing, so a reader that stops is dropped."""

    __slots__ = ("_pending", "_writes")

    def __init__(self) -> None:
        self._pending: int | None = None
        self._writes = 0

    def start(
        self, limit: float, drop: "Callable[[], Awaitable[None]]"
    ) -> "asyncio.Task[None]":
        """Start watching the writes of the running task, bound once as the consumer."""
        return asyncio.create_task(self._watch(limit, drop, asyncio.current_task()))

    def hold(self) -> None:
        """Mark a frame handed to the consumer task that is about to send it."""
        self._writes += 1
        self._pending = self._writes

    def written(self) -> None:
        """Mark the frame as written, the consumer back for the next one."""
        self._pending = None

    async def _watch(
        self,
        limit: float,
        drop: "Callable[[], Awaitable[None]]",
        consumer: "asyncio.Task[Any] | None",
    ) -> None:
        """Drop the stream once two wakes `limit` apart find the same write pending.

        `drop` finalises the response first, then the cancel ends the blocked `send`.
        """
        seen: int | None = None
        while True:
            await asyncio.sleep(limit)
            pending = self._pending
            if pending is not None and pending == seen and consumer is not None:
                logger.info("SSE stream dropped a client that stopped reading")
                try:
                    await drop()
                finally:
                    # A failed drop must not leave the send blocked forever.
                    consumer.cancel()
                return
            seen = pending


class EventWriter[Item](OwnedStreamingResponse):
    """SSE writer over a sync or async source, framing each item it yields.

    It gives the database connections back as it opens, the source closing its own.
    """

    heartbeat_frame: ClassVar[bytes] = _HEARTBEAT_FRAME
    """The comment frame written while the source has nothing to send."""

    def __init__(
        self,
        request: "HttpRequest",
        source: "Iterable[Item | None] | AsyncIterable[Item | None]",
        *,
        heartbeat_seconds: float | None = None,
        clock: "Callable[[], float] | None" = None,
        server_clock: "Callable[[], float] | None" = None,
    ) -> None:
        """Build the stream over a sync or async source of items to frame.

        The heartbeat interval defaults to the backend's `HEARTBEAT_SECONDS` option.
        """
        self._request = request
        self._clock = clock if clock is not None else time.monotonic
        self._server_clock = server_clock if server_clock is not None else time.time
        self._heartbeat_seconds = (
            heartbeat_seconds
            if heartbeat_seconds is not None
            else sse_heartbeat_seconds()
        )
        self._retry_ms = _retry_ms()
        self._opened_at = self._clock()
        self._guard_source_kind(source)
        self._finished = False
        content = self._build_content(source)
        super().__init__(content, content_type=_EVENT_STREAM)
        self["Cache-Control"] = _CACHE_CONTROL
        self[_ACCEL_BUFFERING] = "no"
        set_partial_vary(self)

    @override
    def close(self) -> None:
        """Close the response once, so a stalled stream fires `request_finished` once.

        The stall watchdog closes it ahead of Django, whose own later close is a no-op.
        """
        if self._finished:
            return
        self._finished = True
        super().close()

    def _guard_source_kind(
        self, source: "Iterable[Item | None] | AsyncIterable[Item | None]"
    ) -> None:
        """Refuse a source kind the request's server kind would buffer.

        Django reads a mismatched iterator fully before the first byte, hanging it.
        """
        asgi = isinstance(self._request, ASGIRequest)
        if isinstance(source, AsyncIterable):
            if not asgi:
                msg = (
                    "PatchEventStream got an async source under a WSGI request. "
                    "Django buffers an async iterator fully under WSGI, which "
                    "hangs the stream. Serve this view under ASGI or pass a "
                    "sync source."
                )
                raise ImproperlyConfigured(msg)
        elif asgi:
            msg = (
                "PatchEventStream got a sync source under an ASGI request. "
                "Django buffers a sync iterator fully under ASGI, which hangs "
                "the stream. Pass an async source or serve this view under WSGI."
            )
            raise ImproperlyConfigured(msg)

    def _build_content(
        self, source: "Iterable[Item | None] | AsyncIterable[Item | None]"
    ) -> "Iterator[bytes] | AsyncGenerator[bytes, None]":
        """Return a sync or async byte stream matching the source kind."""
        if isinstance(source, AsyncIterable):
            return self._async_stream(source)
        return self._sync_stream(source)

    def _sync_stream(self, source: "Iterable[Item | None]") -> "Iterator[bytes]":
        """Yield SSE bytes for a sync source, including source-requested heartbeats.

        A blocked `next()` needs a thread to interrupt, so the source yields keepalives.
        """
        sent = 0
        try:
            self._open()
            yield self._opening_frame()
            for item in source:
                if item is None:
                    yield self.heartbeat_frame
                    continue
                frame = self._event_frame(item)
                if not isinstance(item, StreamControl):
                    sent += 1
                yield frame
        finally:
            try:
                self._close_source(source)
            finally:
                self._announce_closed(sent)

    @staticmethod
    def _close_source(source: "Iterable[object]") -> None:
        """Close a generator source so a disconnect leaves nothing suspended.

        A plain iterable has no `close`, and closing a spent generator twice is a no-op.
        """
        close = getattr(source, "close", None)
        if callable(close):
            close()

    async def _async_stream(
        self, source: "AsyncIterable[Item | None]"
    ) -> "AsyncGenerator[bytes, None]":
        """Yield SSE bytes for an async source, interleaving heartbeats.

        One pull task is held across heartbeats so the generator is never re-entered.
        """
        sent = 0
        iterator = source.__aiter__()
        task: asyncio.Future[Item | None] | None = None
        stall = _Stall()
        watch: asyncio.Task[None] | None = None

        async def drop() -> None:
            try:
                await self._cleanup_async(iterator, task)
            finally:
                await sync_to_async(self.close)()

        try:
            await self._aopen()
            if self._heartbeat_seconds > 0:
                watch = stall.start(self._heartbeat_seconds, drop)
            frame = self._opening_frame()
            while True:
                stall.hold()
                yield frame
                stall.written()
                if task is None:
                    task = asyncio.ensure_future(iterator.__anext__())
                done, _ = await asyncio.wait({task}, timeout=self._heartbeat_seconds)
                if not done:
                    frame = self.heartbeat_frame
                    continue
                try:
                    patches = task.result()
                except StopAsyncIteration:
                    break
                finally:
                    task = None
                if patches is None:
                    frame = self.heartbeat_frame
                    continue
                frame = self._event_frame(patches)
                if not isinstance(patches, StreamControl):
                    sent += 1
        finally:
            try:
                await self._cleanup_async(iterator, task, watch)
            finally:
                await self._aannounce_closed(sent)

    async def _cleanup_async(
        self,
        iterator: "AsyncIterator[Item | None]",
        *pending: "asyncio.Future[Any] | None",
    ) -> None:
        """Cancel an in-flight pull and the stall watch, then close the source.

        All tasks are cancelled before any is awaited, so a failed pull strands none.
        """
        futures = [future for future in pending if future is not None]
        for future in futures:
            future.cancel()
        try:
            if futures:
                await asyncio.wait(futures)
            for future in futures:
                error = None if future.cancelled() else future.exception()
                if isinstance(error, Exception) and not isinstance(
                    error, StopAsyncIteration
                ):
                    logger.warning("SSE source failed on disconnect", exc_info=error)
        finally:
            aclose = getattr(iterator, "aclose", None)
            if callable(aclose):
                await aclose()

    @abstractmethod
    def _event_frame(self, item: Item) -> bytes:
        """Return the SSE frame of one item the source yields."""

    def _open(self) -> None:
        """Announce the stream, then give the connections of the request back."""
        self._announce_opened()
        return_connections()

    async def _aopen(self) -> None:
        """Announce the stream, then give the connections of the request back."""
        await self._aannounce_opened()
        await self._return_connections()

    async def _return_connections(self) -> None:
        """Close the connections of the request on its own thread, where it has one.

        Outside a request the thread serves every such stream and socket of the process,
        so closing them there could take one from a query of another.
        """
        if sensitive_context() is not None:
            await sync_to_async(return_connections)()

    def _announce_opened(self) -> None:
        """Report that streaming starts when iteration produces its first frame.

        A failing receiver is logged, so an observer never kills the stream it watches.
        """
        sender = type(self)
        if sse_stream_opened.has_listeners(sender):
            sse_stream_opened.send_robust(sender=sender, request=self._request)

    async def _aannounce_opened(self) -> None:
        """Report the stream opening from the event loop, sync receivers off it."""
        sender = type(self)
        if sse_stream_opened.has_listeners(sender):
            await sse_stream_opened.asend_robust(sender=sender, request=self._request)

    def _opening_frame(self) -> bytes:
        """Return the first frame of the stream, the `retry` hint of a reconnecting."""
        return _retry_frame(self._retry_ms)

    def _announce_closed(self, sent: int) -> None:
        """Fire the close signal with the stream's duration and event count."""
        sender = type(self)
        if sse_stream_closed.has_listeners(sender):
            sse_stream_closed.send_robust(sender=sender, **self._closed_kwargs(sent))

    async def _aannounce_closed(self, sent: int) -> None:
        """Fire the close signal from the event loop, sync receivers off it."""
        sender = type(self)
        if sse_stream_closed.has_listeners(sender):
            await sse_stream_closed.asend_robust(
                sender=sender, **self._closed_kwargs(sent)
            )

    def _closed_kwargs(self, sent: int) -> dict[str, object]:
        """Return the close signal arguments, the duration measured now."""
        return {
            "request": self._request,
            "duration_ms": (self._clock() - self._opened_at) * 1000,
            "envelopes_sent": sent,
        }


class PatchStreamWriter(EventWriter["EventItem"]):
    """Shared SSE writer for manual patches and broker topic messages."""

    def _promise_heartbeat(self) -> None:
        """Name the seconds this stream is silent for at most, so its reader may watch.

        Only a stream that beats by itself promises it, as a sync source may just block.
        """
        self[STREAM_HEARTBEAT] = f"{self._heartbeat_seconds:g}"

    def _control_frame(self, item: "ControlFrame") -> bytes:
        """Serialize a frame that carries no patches."""
        if isinstance(item, StreamRetry):
            return _retry_frame(item.delay)
        backend = partial_backend_manager.get()
        if isinstance(item, StreamEnd):
            return backend.sse_end(item.as_dict()).encode("utf-8")
        if isinstance(item, StreamHello):
            return self._identified(item, backend.sse_hello(item.as_dict()))
        return self._identified(item, backend.sse_skip(item.as_dict()))

    @override
    def _event_frame(self, item: "EventItem") -> bytes:
        """Serialize a patch envelope or stream control object as an SSE frame."""
        if isinstance(item, StreamControl):
            return self._control_frame(item)
        backend = partial_backend_manager.get()
        message_envelope = getattr(item, "envelope", None)
        server_time = int(self._server_clock() * 1000)
        if isinstance(item, Envelope):
            envelope = item
        elif isinstance(message_envelope, Envelope):
            return self._message_frame(
                backend, message_envelope, cast("_TopicMessage", item), server_time
            )
        elif callable(message_envelope):
            envelope = cast("Callable[[], Envelope]", message_envelope)()
        else:
            msg = "SSE patch sources must yield a patch, envelope, or message."
            raise TypeError(msg)
        meta = StreamMeta(server_time=server_time)
        return backend.sse_stream_event(envelope, meta).encode("utf-8")

    def _message_frame(
        self,
        backend: "PartialProtocolBackend",
        envelope: Envelope,
        message: "_TopicMessage",
        server_time: int,
    ) -> bytes:
        """Serialize one topic message with the `id` line the stream gives it.

        A message with seq 0 is unnumbered, so it carries no position and no id.
        """
        frame = backend.sse_stream_event(envelope, StreamMeta.of(message, server_time))
        if message.seq == 0:
            return frame.encode("utf-8")
        return self._identified(message, frame)

    def _identified(self, item: "StreamPosition | StreamHello", frame: str) -> bytes:
        """Prefix a codec frame with the `id` line `event_id` gives it, if any."""
        event_id = self.event_id(item)
        if event_id is not None and _UNSAFE_ID.isdisjoint(event_id):
            frame = f"id: {event_id}\n{frame}"
        return frame.encode("utf-8")

    def event_id(self, frame: "StreamPosition | StreamHello") -> str | None:
        """Return the SSE `id` of a message, skip or hello frame, or None to send none.

        The writer adds it to the codec's frame, so every protocol backend carries it.
        """
        return None


def sse_options_valid(value: object) -> TypeGuard[dict[str, object] | None]:
    """Whether `value` is a usable `OPTIONS["SSE"]`, a dict or None for the defaults."""
    return value is None or isinstance(value, dict)


def retry_ms_valid(value: object) -> TypeGuard[int]:
    """Whether `value` is a usable `RETRY_MS`, a whole number of milliseconds from 0."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def heartbeat_seconds_valid(value: object) -> TypeGuard[float]:
    """Whether `value` is a usable `HEARTBEAT_SECONDS`, a finite number above zero."""
    return positive_number(value, math.inf)


def _sse_option[T](
    option: str, usable: "Callable[[object], TypeGuard[T]]", expected: str, default: T
) -> T:
    """Return one SSE option of the active backend, its default when it is None.

    A value outside its shape raises, as the stream must not hide a misconfiguration.
    """
    where = f"PARTIAL_BACKENDS OPTIONS[{SSE_OPTION!r}]"
    options = partial_backend_manager.get().options.get(SSE_OPTION)
    sse = require(where, options, sse_options_valid, "a dict or None")
    value = None if sse is None else sse.get(option)
    if value is None:
        return default
    return require(f"{where}[{option!r}]", value, usable, expected)


def _retry_frame(delay: int) -> bytes:
    """Return the SSE frame naming the milliseconds a reader waits before it returns."""
    return f"retry: {delay}\n\n".encode()


def _retry_ms() -> int:
    """Return the `retry` a stream opens with, refusing a `RETRY_MS` of no shape."""
    return _sse_option(
        RETRY_OPTION, retry_ms_valid, "an int of milliseconds from 0", _DEFAULT_RETRY_MS
    )


def sse_heartbeat_seconds() -> float:
    """Return the SSE heartbeat interval, refusing a misfit `HEARTBEAT_SECONDS`."""
    return float(
        _sse_option(
            HEARTBEAT_OPTION,
            heartbeat_seconds_valid,
            "a finite number above 0",
            _DEFAULT_HEARTBEAT_SECONDS,
        )
    )


class PatchEventStream(PatchStreamWriter):
    """SSE response that emits manually supplied patch envelopes."""

    def __init__(
        self,
        request: "HttpRequest",
        source: "Iterable[Patches | None] | AsyncIterable[Patches | None]",
        *,
        heartbeat_seconds: float | None = None,
        clock: "Callable[[], float] | None" = None,
    ) -> None:
        """Build a compatible manual stream from a sync or async patch source."""
        super().__init__(
            request, source, heartbeat_seconds=heartbeat_seconds, clock=clock
        )
        if isinstance(source, AsyncIterable) and self._heartbeat_seconds > 0:
            self._promise_heartbeat()


__all__ = [
    "HEARTBEAT_OPTION",
    "RETRY_OPTION",
    "SSE_OPTION",
    "EventWriter",
    "PatchEventStream",
    "PatchStreamWriter",
    "heartbeat_seconds_valid",
    "retry_ms_valid",
    "sse_heartbeat_seconds",
    "sse_options_valid",
]
