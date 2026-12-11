import asyncio
import json
from collections.abc import Callable
from dataclasses import replace

import pytest
from django.contrib.auth.models import AnonymousUser

from next.partial import Envelope, JsonPartialProtocolBackend, StreamMeta
from next.realtime import frames
from next.realtime.messages import Message
from next.realtime.socket import Handshake, TopicSocket
from next.testing.realtime import MemoryPort
from tests.benchmarks.factories import (
    medium_envelope,
    run_without_loop,
    small_envelope,
    topic_message,
)


_MESSAGE = topic_message()
_META = StreamMeta(
    server_time=1_700_000_000_000,
    topic=_MESSAGE.topic,
    seq=_MESSAGE.seq,
    epoch=_MESSAGE.epoch,
)
_FRAME_ROUNDS = 2000


class TestBenchSseFrame:
    """Serialise one topic envelope into an SSE event frame."""

    @pytest.mark.parametrize(
        "envelope_factory", [small_envelope, medium_envelope], ids=["small", "medium"]
    )
    @pytest.mark.benchmark(group="realtime.frame")
    def test_envelope(
        self, envelope_factory: Callable[[], Envelope], benchmark
    ) -> None:
        backend = JsonPartialProtocolBackend()
        envelope = envelope_factory()
        benchmark(backend.sse_stream_event, envelope, _META)


class TestBenchWebSocketFrame:
    """Encode one message as a WebSocket patches frame, on a running loop when it needs one."""

    @pytest.mark.benchmark(group="realtime.frame")
    def test_patches_frame(self, benchmark) -> None:
        backend = JsonPartialProtocolBackend()
        text = benchmark(
            frames.patches, _MESSAGE, backend, server_time=_META.server_time
        )
        assert json.loads(text)["type"] == "patches"

    @pytest.mark.benchmark(group="realtime.frame")
    def test_socket_frame_first(self, benchmark) -> None:
        """A message no other subscriber of the loop has encoded yet."""
        socket = _socket()

        def fresh() -> tuple[tuple[Message], dict[str, object]]:
            return (replace(_MESSAGE),), {}

        def frame(message: Message) -> str:
            return run_without_loop(socket._frame_for(message))

        async def measure() -> str:
            return benchmark.pedantic(
                frame, setup=fresh, rounds=_FRAME_ROUNDS, warmup_rounds=100
            )

        assert json.loads(asyncio.run(measure()))["type"] == "patches"

    @pytest.mark.benchmark(group="realtime.frame")
    def test_socket_frame_shared(self, benchmark) -> None:
        """A message another subscriber of the loop has encoded already."""
        socket = _socket()

        def frame() -> str:
            return run_without_loop(socket._frame_for(_MESSAGE))

        async def measure() -> str:
            return benchmark(frame)

        assert json.loads(asyncio.run(measure()))["type"] == "patches"


def _socket() -> TopicSocket:
    return TopicSocket(
        MemoryPort(), Handshake("key", AnonymousUser(), None), heartbeat=25.0
    )
