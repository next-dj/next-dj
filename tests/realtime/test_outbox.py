import asyncio
import json

import pytest

from next.partial import JsonPartialProtocolBackend
from next.realtime import frames
from next.realtime.messages import Message
from next.realtime.outbox import Outbox, View, outbox
from tests.support.realtime import refresh_envelope


def _message(seq: int = 1) -> Message:
    return Message("poll:1", seq, refresh_envelope(), 0.0, "e")


class _Unhashable:
    """A transform no dictionary can key."""

    __hash__ = None

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, message: Message) -> object:
        self.calls += 1
        return refresh_envelope()


class _TextBackend(JsonPartialProtocolBackend):
    """A codec whose stream data is text, which no send can splice."""

    content_type = "application/x-custom"


def test_one_view_encodes_a_message_once_and_another_view_anew() -> None:
    backend = JsonPartialProtocolBackend()

    async def scenario() -> None:
        box = Outbox()
        message = _message()
        times = iter([1, 2, 3])
        view = View(backend, None, identified=True)
        first = await box.frame(message, view, lambda: next(times))
        assert await box.frame(message, view, lambda: next(times)) is first
        other = await box.frame(message, view._replace(identified=False), lambda: 9)
        assert other is not first
        assert json.loads(first.text(42))["data"]["server_time"] == 42
        assert outbox() is outbox()

    asyncio.run(scenario())


def test_an_unhashable_transform_is_encoded_for_each_subscriber() -> None:
    transform = _Unhashable()

    async def scenario() -> None:
        box = Outbox()
        view = View(JsonPartialProtocolBackend(), transform, identified=False)
        message = _message()
        await box.frame(message, view, lambda: 1)
        await box.frame(message, view, lambda: 1)

    asyncio.run(scenario())
    assert transform.calls == 2


def test_an_unnumbered_message_skips_an_unhashable_transform() -> None:
    transform = _Unhashable()

    async def scenario() -> frames.SharedFrame:
        view = View(JsonPartialProtocolBackend(), transform, identified=True)
        return await Outbox().frame(_message(seq=0), view, lambda: 1)

    frame = asyncio.run(scenario())
    assert json.loads(frame.text(7))["type"] == "patches"
    assert transform.calls == 0


def test_a_text_codec_frame_keeps_the_time_it_was_encoded_at() -> None:
    backend = _TextBackend()
    frame = frames.shared_patches(_message(), backend, server_time=5)
    assert frame.tail is None
    assert frame.text(9) == frame.head
    assert '\\"server_time\\":5' in frame.head


def test_a_cancelled_encoding_is_left_quietly() -> None:
    async def scenario() -> None:
        box = Outbox()
        gate = asyncio.Event()

        async def slow(message: Message) -> object:
            await gate.wait()
            return refresh_envelope()

        view = View(JsonPartialProtocolBackend(), slow, identified=True)
        waiting = asyncio.ensure_future(box.frame(_message(), view, lambda: 1))
        await asyncio.sleep(0)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        [held] = list(box._frames._entries.values())
        held.frame.cancel()
        with pytest.raises(asyncio.CancelledError):
            await held.frame

    asyncio.run(scenario())
