import asyncio
import contextlib
import logging
import threading
from collections.abc import Sequence

import pytest

from next.realtime.errors import BrokerConnectionError
from next.realtime.hub import BrokerFeed, Hub, Hubs, Inbox
from next.realtime.messages import Message
from tests.support.realtime import refresh_envelope
from tests.support.waits import QUIET, until, until_loop


def _message(topic: str = "poll:1", seq: int = 1) -> Message:
    return Message(topic, seq, refresh_envelope(), 0.0, "e")


class _Feed(BrokerFeed):
    """A feed the test drives, recording every command it gets."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[str, ...]]] = []
        self.queue: asyncio.Queue[Sequence[Message] | BaseException] = asyncio.Queue()
        self.closed = False
        self.listen_error: BaseException | None = None
        self.unlisten_error: BaseException | None = None
        self.close_error: BaseException | None = None

    async def listen(self, topics: Sequence[str]) -> None:
        self.calls.append(("listen", tuple(topics)))
        if self.listen_error is not None:
            raise self.listen_error

    async def unlisten(self, topics: Sequence[str]) -> None:
        self.calls.append(("unlisten", tuple(topics)))
        if self.unlisten_error is not None:
            raise self.unlisten_error

    async def receive(self) -> Sequence[Message]:
        item = await self.queue.get()
        if isinstance(item, BaseException):
            raise item
        return item

    async def aclose(self) -> None:
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


class _Opened:
    def __init__(self) -> None:
        self.feeds: list[_Feed] = []
        self.dropped: list[tuple[Message, int]] = []

    def __call__(self, probe: float) -> _Feed:
        feed = _Feed()
        self.feeds.append(feed)
        return feed

    def drop(self, message: Message, count: int) -> None:
        self.dropped.append((message, count))

    def hub(self, size: int = 4) -> Hub:
        return Hub(self, size=size, dropped=self.drop)


def test_an_inbox_drops_its_oldest_and_ends_with_its_error_after_the_queue() -> None:
    async def scenario() -> None:
        inbox = Inbox(1)
        assert inbox.put(_message(seq=1))
        assert not inbox.put(_message(seq=2))
        inbox.fail(BrokerConnectionError("first"))
        inbox.fail(BrokerConnectionError("second"))
        assert (await inbox.get(1)).seq == 2
        with pytest.raises(BrokerConnectionError, match="first"):
            await inbox.get(1)

    asyncio.run(scenario())


def test_an_inbox_failed_while_waiting_raises_at_once() -> None:
    async def scenario() -> None:
        inbox = Inbox(1)
        waiting = asyncio.ensure_future(inbox.get(5))
        await asyncio.sleep(0)
        inbox.fail(BrokerConnectionError("gone"))
        with pytest.raises(BrokerConnectionError, match="gone"):
            await waiting

    asyncio.run(scenario())


def test_streams_share_one_feed_and_one_decoded_message() -> None:
    opened = _Opened()

    async def scenario() -> None:
        hub = opened.hub()
        async with (
            hub.subscription(["poll:1"], wait=1) as first,
            hub.subscription(["poll:1", "poll:2"], wait=1) as second,
        ):
            [feed] = opened.feeds
            assert feed.calls == [("listen", ("poll:1",)), ("listen", ("poll:2",))]
            assert hub.topics == {"poll:1", "poll:2"}
            message = _message()
            feed.queue.put_nowait([message, _message("poll:9")])
            assert await anext(first) is message
            assert await anext(second) is message
        await until_loop(lambda: feed.closed)
        assert hub.topics == frozenset()

    asyncio.run(scenario())


def test_a_topic_one_stream_leaves_is_unlistened_while_another_reads() -> None:
    opened = _Opened()

    async def scenario() -> None:
        hub = opened.hub()
        async with hub.subscription(["poll:1"], wait=0.01) as kept:
            async with hub.subscription(["poll:2"], wait=1):
                pass
            [feed] = opened.feeds
            await until_loop(lambda: ("unlisten", ("poll:2",)) in feed.calls)
            assert await anext(kept) is None
            feed.unlisten_error = OSError("down")
            async with hub.subscription(["poll:3"], wait=1):
                pass
            await until_loop(lambda: feed.calls[-1] == ("unlisten", ("poll:3",)))
        await until_loop(lambda: feed.closed)

    asyncio.run(scenario())


def test_a_full_inbox_reports_its_drop() -> None:
    opened = _Opened()

    async def scenario() -> None:
        hub = opened.hub(size=1)
        async with hub.subscription(["poll:1"], wait=1) as stream:
            [feed] = opened.feeds
            first, second = _message(seq=1), _message(seq=2)
            feed.queue.put_nowait([first, second])
            assert await anext(stream) is second

    asyncio.run(scenario())
    assert opened.dropped == [(_message(seq=2), 1)]


def test_a_failed_listen_ends_every_waiting_stream_and_reopens_later(
    caplog: pytest.LogCaptureFixture,
) -> None:
    opened = _Opened()

    async def scenario() -> None:
        hub = opened.hub()
        hub._open_feed = _failing(opened, OSError("refused"))
        with pytest.raises(BrokerConnectionError) as caught:
            async with hub.subscription(["poll:1"], wait=1):
                pytest.fail("A failed subscription cannot enter the context")
        assert isinstance(caught.value.__cause__, OSError)
        hub._open_feed = opened
        async with hub.subscription(["poll:1"], wait=1):
            assert len(opened.feeds) == 2

    asyncio.run(scenario())
    assert "feed failed" in caplog.text


def _failing(opened: _Opened, error: BaseException):
    def open_feed(probe: float) -> _Feed:
        feed = opened(probe)
        feed.listen_error = error
        return feed

    return open_feed


def test_a_cancelled_stream_leaves_a_listen_it_shares_running() -> None:
    opened = _Opened()

    async def scenario() -> None:
        hub = opened.hub()
        gate = asyncio.Event()

        async def slow_listen(topics: Sequence[str]) -> None:
            await gate.wait()

        entered = asyncio.Event()

        async def stream() -> None:
            async with hub.subscription(["poll:1"], wait=1):
                entered.set()
                await asyncio.Event().wait()

        hub._ensure(1).listen = slow_listen
        first = asyncio.ensure_future(stream())
        second = asyncio.ensure_future(stream())
        await asyncio.sleep(QUIET)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        gate.set()
        await entered.wait()
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second

    asyncio.run(scenario())


def test_a_feed_that_fails_while_read_ends_its_streams(
    caplog: pytest.LogCaptureFixture,
) -> None:
    opened = _Opened()

    async def scenario() -> None:
        hub = opened.hub()
        async with hub.subscription(["poll:1"], wait=1) as stream:
            [feed] = opened.feeds
            feed.close_error = OSError("stuck")
            feed.queue.put_nowait(RuntimeError("boom"))
            with pytest.raises(BrokerConnectionError, match="subscription failed"):
                await anext(stream)
            await until_loop(lambda: feed.closed)
        hub._fail(feed, BrokerConnectionError("stale"))

    with caplog.at_level(logging.WARNING, "next.realtime.hub"):
        asyncio.run(scenario())
    assert "Could not close a realtime broker feed" in caplog.text


def test_a_closed_hub_ends_its_streams_with_a_broker_error() -> None:
    opened = _Opened()

    async def scenario() -> None:
        hub = opened.hub()
        await hub.aclose()
        async with hub.subscription(["poll:1"], wait=1) as stream:
            await hub.aclose()
            with pytest.raises(BrokerConnectionError, match="broker closed"):
                await anext(stream)

    asyncio.run(scenario())


def test_hubs_build_one_hub_per_loop_and_close_each_on_its_loop() -> None:
    opened = _Opened()
    hubs = Hubs(opened, size=4, dropped=opened.drop)
    started = threading.Event()
    stop: list[asyncio.AbstractEventLoop] = []
    other_hubs: list[Hub] = []

    def serve() -> None:
        loop = asyncio.new_event_loop()
        stop.append(loop)

        async def hold() -> None:
            other_hubs.append(hubs.get())
            started.set()
            await asyncio.Event().wait()

        holding = loop.create_task(hold())
        loop.run_forever()
        holding.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            loop.run_until_complete(holding)
        loop.close()

    thread = threading.Thread(target=serve)
    thread.start()
    assert started.wait(5)

    async def scenario() -> None:
        hub = hubs.get()
        assert hubs.get() is hub
        assert hub is not other_hubs[0]
        await hubs.aclose()
        assert hubs.get() is not hub
        hubs.close()

    asyncio.run(scenario())
    [hub] = other_hubs
    until(lambda: not hubs._hubs)
    hubs.forget()
    stop[0].call_soon_threadsafe(stop[0].stop)
    thread.join(5)
    del hub


def test_hubs_skip_a_loop_that_stopped() -> None:
    opened = _Opened()
    hubs = Hubs(opened, size=4, dropped=opened.drop)
    loop = asyncio.new_event_loop()

    async def build() -> Hub:
        return hubs.get()

    held = loop.run_until_complete(build())
    hubs.close()
    assert not hubs._hubs
    hubs._hubs[loop] = held
    asyncio.run(hubs.aclose())
    assert not hubs._hubs
    loop.close()
