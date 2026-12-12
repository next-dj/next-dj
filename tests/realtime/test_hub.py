import asyncio
import contextlib
import logging
import threading
from collections.abc import Callable, Coroutine, Iterator, Sequence

import pytest

from next.realtime import hub as hub_module
from next.realtime.errors import BrokerConnectionError
from next.realtime.hub import BrokerFeed, Hub, Inbox, PerLoop
from next.realtime.messages import Message
from tests.support.logs import count_logged
from tests.support.realtime import refresh_envelope
from tests.support.waits import QUIET, WAIT, until_loop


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


def test_a_closed_hub_waits_for_its_reader_without_swallowing_its_own_cancel() -> None:
    opened = _Opened()

    async def scenario() -> None:
        hub = opened.hub()
        hub._ensure(1)
        hub._live = hub._live._replace(reader=asyncio.ensure_future(_unyielding()))
        closing = asyncio.ensure_future(hub.aclose())
        await asyncio.sleep(0)
        closing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await closing

    asyncio.run(scenario())


async def _unyielding() -> None:
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.Event().wait()
    await asyncio.Event().wait()


class _Resource:
    """A loop resource that records the loops closing it, failing if told to."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.closed_on: list[asyncio.AbstractEventLoop] = []
        self.gate: asyncio.Event | None = None
        self.finished = threading.Event()

    async def aclose(self) -> None:
        self.closed_on.append(asyncio.get_running_loop())
        try:
            if self.gate is not None:
                await self.gate.wait()
            if self.error is not None:
                raise self.error
        finally:
            self.finished.set()


class _Resources:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.built: list[tuple[asyncio.AbstractEventLoop, _Resource]] = []

    def __call__(self) -> _Resource:
        resource = _Resource(self.error)
        self.built.append((asyncio.get_running_loop(), resource))
        return resource

    def closed(self) -> list[bool]:
        return [resource.closed_on == [loop] for loop, resource in self.built]


class _Serving:
    """An event loop running in a thread of its own until the test stops it."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, name="test-serving-loop")
        self.thread.start()

    def _run(self) -> None:
        self.loop.run_forever()
        self.loop.run_until_complete(self.loop.shutdown_asyncgens())
        self.loop.close()

    def run[T](self, work: Coroutine[object, object, T]) -> T:
        return asyncio.run_coroutine_threadsafe(work, self.loop).result(WAIT)

    def stop(self) -> None:
        if self.thread.is_alive():
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(WAIT)


@pytest.fixture()
def serving() -> Iterator[_Serving]:
    held = _Serving()
    yield held
    held.stop()


def _idle(per_loop: PerLoop[_Resource]) -> asyncio.AbstractEventLoop:
    loop = asyncio.new_event_loop()

    async def build() -> None:
        per_loop.get()

    loop.run_until_complete(build())
    return loop


def _shut(loop: asyncio.AbstractEventLoop) -> None:
    loop.run_until_complete(loop.shutdown_asyncgens())
    loop.close()


def test_a_loop_closes_its_resource_once_as_asyncio_run_ends() -> None:
    resources = _Resources()
    per_loop = PerLoop(resources)

    async def scenario() -> None:
        assert per_loop.get() is per_loop.get()

    asyncio.run(scenario())
    assert resources.closed() == [True]
    assert per_loop.loops() == ()


@pytest.mark.parametrize("asynchronous", [False, True])
def test_a_close_waits_for_a_running_loop_and_leaves_an_idle_one_to_its_shutdown(
    serving: _Serving, *, asynchronous: bool
) -> None:
    resources = _Resources()
    per_loop = PerLoop(resources)
    serving.run(_built(per_loop))
    idle = _idle(per_loop)
    if asynchronous:
        asyncio.run(per_loop.aclose())
    else:
        per_loop.close()
    assert resources.closed() == [True, False]
    assert per_loop.loops() == ()
    serving.stop()
    _shut(idle)
    assert resources.closed() == [True, True]


async def _built(per_loop: PerLoop[_Resource]) -> None:
    per_loop.get()


def test_a_close_on_the_loop_itself_runs_once_the_caller_yields() -> None:
    resources = _Resources()
    per_loop = PerLoop(resources)

    async def scenario() -> None:
        per_loop.get()
        per_loop.close()
        assert resources.closed() == [False]
        await until_loop(lambda: resources.closed() == [True])

    asyncio.run(scenario())


def test_an_aclose_closes_the_running_loop_resource_before_it_returns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    resources = _Resources(OSError("stuck"))
    per_loop = PerLoop(resources)

    async def scenario() -> None:
        first = per_loop.get()
        await per_loop.aclose()
        assert resources.closed() == [True]
        assert per_loop.get() is not first

    with caplog.at_level(logging.WARNING, "next.realtime.hub"):
        asyncio.run(scenario())
    assert resources.closed() == [True, True]
    assert count_logged(caplog, "next.realtime.hub", "Could not close a realtime") == 2


@pytest.mark.parametrize("trigger", ["close", "aclose", "get"])
def test_a_loop_closed_without_its_shutdown_drops_its_resource_with_a_warning(
    caplog: pytest.LogCaptureFixture, trigger: str
) -> None:
    resources = _Resources()
    per_loop = PerLoop(resources)
    idle = _idle(per_loop)
    idle.close()
    with caplog.at_level(logging.WARNING, "next.realtime.hub"):
        if trigger == "close":
            per_loop.close()
        elif trigger == "aclose":
            asyncio.run(per_loop.aclose())
        else:
            asyncio.run(_built(per_loop))
    assert "dropped unclosed" in caplog.text
    assert idle not in per_loop.loops()
    assert resources.closed()[0] is False


def test_a_close_logs_a_loop_that_closed_before_it_took_the_close(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, serving: _Serving
) -> None:
    resources = _Resources()
    per_loop = PerLoop(resources)
    serving.run(_built(per_loop))

    scheduled = serving.loop.call_soon_threadsafe

    def refuse(callback: Callable[..., object], *args: object) -> object:
        if args:
            return scheduled(callback, *args)
        msg = "Event loop is closed"
        raise RuntimeError(msg)

    monkeypatch.setattr(serving.loop, "call_soon_threadsafe", refuse)
    with caplog.at_level(logging.WARNING, "next.realtime.hub"):
        per_loop.close()
    monkeypatch.undo()
    serving.stop()
    assert "dropped unclosed" in caplog.text
    assert resources.closed() == [True]


def test_a_close_logs_a_cancelled_close_of_another_loop(
    caplog: pytest.LogCaptureFixture, serving: _Serving
) -> None:
    resources = _Resources(asyncio.CancelledError())
    per_loop = PerLoop(resources)
    serving.run(_built(per_loop))
    with caplog.at_level(logging.WARNING, "next.realtime.hub"):
        per_loop.close()
    assert "Could not close a realtime resource" in caplog.text
    assert resources.closed() == [True]


def test_a_close_logs_the_resources_still_closing_past_its_bound(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, serving: _Serving
) -> None:
    monkeypatch.setattr(hub_module, "CLOSE_TIMEOUT", QUIET)
    resources = _Resources()
    per_loop = PerLoop(resources)
    serving.run(_built(per_loop))
    [(_, resource)] = resources.built
    gate = serving.run(_gate())
    resource.gate = gate
    with caplog.at_level(logging.WARNING, "next.realtime.hub"):
        per_loop.close()
    assert "did not close within" in caplog.text
    serving.loop.call_soon_threadsafe(gate.set)
    assert resource.finished.wait(WAIT)
    serving.stop()
    assert resources.closed() == [True]


async def _gate() -> asyncio.Event:
    return asyncio.Event()
