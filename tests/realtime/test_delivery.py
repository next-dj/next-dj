import asyncio
import datetime as dt
import logging
import math
import threading
from collections.abc import Awaitable, Callable, Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from django.db import transaction
from django.test import RequestFactory, TestCase
from django.utils.translation import gettext_lazy, override

from next.partial import Envelope, Patch, Patches
from next.partial.errors import PatchValueError
from next.partial.headers import REQUEST_ID
from next.partial.manager import partial_backend_manager
from next.partial.stream import StreamMeta
from next.realtime import (
    MemoryBroker,
    TopicPayloadError,
    apublish,
    delivery,
    outbox,
    publish,
)
from next.realtime.frames import shared_patches
from next.realtime.messages import Message
from next.realtime.redis.codec import decode_message, encode_body
from next.realtime.roster import announce
from next.realtime.signals import message_published, publish_failed
from next.serializers import MAX_DEPTH
from next.testing import SignalRecorder


def _envelope(*patches: Patch, **metadata) -> Envelope:
    return Envelope(version="v1", ops=patches, **metadata)


def test_publish_safe_event_delivers_and_signals_message(
    memory_broker: MemoryBroker,
) -> None:
    with memory_broker.subscribe(["room:1"], timeout=0.01) as messages:
        with SignalRecorder(message_published) as recorder:
            returned = publish(
                "room:1",
                Patches(None).event("room:update", {"count": 2}),
                on_commit=False,
            )
        message = next(messages)
    event = recorder.events_for(message_published)[0]
    assert event.kwargs["topic"] == "room:1"
    assert event.kwargs["message"] == message
    assert message is not None
    assert message.seq == 1
    assert returned == message


def test_publish_partial_request_copies_request_id(memory_broker: MemoryBroker) -> None:
    request = RequestFactory().post(
        "/vote/",
        HTTP_X_NEXT_REQUEST="1",
        **{f"HTTP_{REQUEST_ID.upper().replace('-', '_')}": "request-7"},
    )
    with memory_broker.subscribe(["poll:1"], timeout=0.01) as messages:
        publish("poll:1", Patches(request).refresh(zone="results"), on_commit=False)
        message = next(messages)
    assert message is not None
    assert message.envelope.request_id == "request-7"


def test_publish_request_without_id_keeps_explicit_echo_only(
    memory_broker: MemoryBroker,
) -> None:
    request = RequestFactory().get("/")
    with memory_broker.subscribe(["poll:1"], timeout=0.01) as messages:
        publish("poll:1", Patches(request).refresh(zone="results"), on_commit=False)
        publish(
            "poll:1",
            Patches(request, echo_of="explicit").refresh(zone="results"),
            on_commit=False,
        )
        first = next(messages)
        second = next(messages)
    assert first is not None
    assert first.envelope.request_id is None
    assert second is not None
    assert second.envelope.request_id == "explicit"


@pytest.mark.django_db()
def test_publish_in_transaction_delivers_after_commit(
    memory_broker: MemoryBroker,
) -> None:
    with (
        SignalRecorder(message_published) as recorder,
        TestCase.captureOnCommitCallbacks(execute=True),
        transaction.atomic(),
    ):
        assert publish("poll:commit", Patches(None).refresh(zone="results")) is None
        assert recorder.events_for(message_published) == []
    assert len(recorder.events_for(message_published)) == 1
    assert memory_broker.positions(["poll:commit"])["poll:commit"].seq == 1


def test_publish_on_commit_registers_on_requested_alias(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registered = {}

    def capture(callback, using=None, **kwargs):
        registered.update(callback=callback, using=using, options=kwargs)

    monkeypatch.setattr(delivery.transactions, "on_commit", capture)
    publish("poll:db-alias", Patches(None).refresh(zone="results"), using="analytics")
    assert registered["using"] == "analytics"
    assert registered["options"] == {"robust": True}
    assert registered["callback"].__qualname__ == "publish('poll:db-alias')"


@pytest.mark.django_db()
def test_publish_rolled_back_transaction_drops_message(
    memory_broker: MemoryBroker,
) -> None:
    with SignalRecorder(message_published) as recorder, transaction.atomic():
        publish("poll:rollback", Patches(None).refresh(zone="results"))
        transaction.set_rollback(True)
    assert recorder.events_for(message_published) == []
    assert memory_broker.positions(["poll:rollback"])["poll:rollback"].seq == 0


async def test_apublish_returns_numbered_message_and_signals(
    memory_broker: MemoryBroker,
) -> None:
    with SignalRecorder(message_published) as recorder:
        message = await apublish("poll:async", Patches(None).refresh(zone="results"))
    assert message.seq == 1
    assert recorder.events_for(message_published)[0].kwargs["message"] == message
    assert memory_broker.positions(["poll:async"])["poll:async"].seq == 1


async def test_apublish_async_receiver_is_awaited_before_return(
    memory_broker: MemoryBroker,
) -> None:
    received = []

    async def receiver(sender, **kwargs):
        await asyncio.sleep(0)
        received.append(kwargs["message"])

    message_published.connect(receiver, sender=MemoryBroker)
    try:
        message = await apublish("poll:async", Patches(None).refresh(zone="results"))
        assert received == [message]
    finally:
        message_published.disconnect(receiver, sender=MemoryBroker)


def _built(detail: dict[str, object]) -> tuple[object, Callable[[], object]]:
    patches = Patches(None).event("poll:update", detail)
    return patches, lambda: patches.toast("late")


def _hand_built(detail: dict[str, object]) -> tuple[object, Callable[[], object]]:
    ops = [Patch(op="event", extras={"name": "poll:update", "detail": detail})]
    late = Patch(op="morph", html="<p>private</p>")
    return Envelope(version="v1", ops=ops), lambda: ops.append(late)


@pytest.mark.parametrize("build", [_built, _hand_built], ids=["builder", "envelope"])
def test_publish_deferred_payload_mutation_is_not_delivered(
    memory_broker: MemoryBroker,
    monkeypatch: pytest.MonkeyPatch,
    build: Callable[[dict[str, object]], tuple[object, Callable[[], object]]],
) -> None:
    callbacks = []
    monkeypatch.setattr(
        delivery.transactions,
        "on_commit",
        lambda callback, **kwargs: callbacks.append(callback),
    )
    detail = {"choices": []}
    payload, add_late = build(detail)
    publish("poll:snapshot", payload)
    detail["choices"].append("late")
    add_late()
    with memory_broker.subscribe(["poll:snapshot"], timeout=0.01) as messages:
        callbacks[0]()
        message = next(messages)
    assert message is not None
    assert [patch.op for patch in message.envelope.ops] == ["event"]
    assert message.envelope.ops[0].extras["detail"] == {"choices": []}


@pytest.mark.parametrize(
    "envelope",
    [
        _envelope(Patch(op="morph", html="<p>private</p>")),
        _envelope(Patch(op="custom")),
        _envelope(Patch(op="refresh", html="<p>private</p>")),
        _envelope(assets=(object(),)),
        _envelope(form=object()),
        _envelope(csrf={"token": "secret"}),
    ],
)
def test_publish_unsafe_envelope_advises_a_refresh(envelope: Envelope) -> None:
    with pytest.raises(TopicPayloadError, match=r"Send refresh\(zone=\.\.\.\)"):
        publish("room:1", envelope, on_commit=False)


async def _publish_now(topic: str, patches: object) -> Message:
    return publish(topic, patches, on_commit=False)


_SENDERS = pytest.mark.parametrize(
    "send", [_publish_now, apublish], ids=["publish", "apublish"]
)


@_SENDERS
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(gettext_lazy("Yes"), "Ja", id="lazy-text"),
        pytest.param(dt.date(2026, 1, 2), "2026-01-02", id="date"),
        pytest.param(Decimal("1.50"), "1.50", id="decimal"),
        pytest.param(UUID(int=7), str(UUID(int=7)), id="uuid"),
    ],
)
async def test_a_builder_value_is_published_in_the_publishers_language(
    memory_broker: MemoryBroker,
    send: Callable[[str, object], Awaitable[Message]],
    value: object,
    expected: str,
) -> None:
    with override("de"):
        message = await send("room:1", Patches(None).event("saved", {"v": value}))
    assert message.envelope.ops[0].extras["detail"] == {"v": expected}


def _cycle() -> list[object]:
    rows: list[object] = []
    rows.append(rows)
    return rows


def _nested() -> list[object]:
    rows: list[object] = []
    for _ in range(200_000):
        rows = [rows]
    return rows


@_SENDERS
@pytest.mark.parametrize(
    ("value", "cause"),
    [
        pytest.param(lambda: Decimal("1.50"), "Decimal is not JSON", id="decimal"),
        pytest.param(lambda: math.nan, "not JSON compliant", id="nan"),
        pytest.param(lambda: "\ud800", "surrogates not allowed", id="surrogate"),
        pytest.param(_cycle, "Circular reference", id="cycle"),
        pytest.param(_nested, "JSON cannot carry", id="too-deep"),
    ],
)
async def test_a_hand_built_value_json_cannot_carry_is_refused_with_its_cause(
    memory_broker: MemoryBroker,
    send: Callable[[str, object], Awaitable[Message]],
    value: Callable[[], object],
    cause: str,
) -> None:
    extras = {"name": "saved", "detail": {"v": value()}}
    with pytest.raises(TopicPayloadError, match=cause) as caught:
        await send("room:1", _envelope(Patch(op="event", extras=extras)))
    assert "refresh(zone=" not in str(caught.value)
    assert memory_broker.positions(["room:1"])["room:1"].seq == 0


def test_the_deepest_value_a_builder_takes_fits_every_frame(
    memory_broker: MemoryBroker,
) -> None:
    detail: dict[str, object] = {}
    for _ in range(MAX_DEPTH - 1):
        detail = {"v": detail}
    message = publish("room:1", Patches(None).event("saved", detail), on_commit=False)
    backend = partial_backend_manager.get()
    meta = StreamMeta.of(message, 1)
    assert decode_message(f"{message.seq}\n{message.epoch}\n{encode_body(message)}")
    assert backend.sse_stream_event(message.envelope, meta).encode()
    assert shared_patches(message, backend, server_time=1).text(1)
    with pytest.raises(PatchValueError, match="nests too deep"):
        Patches(None).event("saved", {"v": detail})


def test_two_publishes_of_one_builder_share_nothing(
    memory_broker: MemoryBroker,
) -> None:
    patches = Patches(None).event("saved", {"id": 1})
    staff = publish("staff", patches, on_commit=False)
    public = publish("public", patches, on_commit=False)
    staff.envelope.ops[0].extras["detail"]["note"] = "staff only"
    assert public.envelope.ops[0].extras["detail"] == {"id": 1}
    assert patches.envelope().ops[0].extras["detail"] == {"id": 1}


def test_publish_non_envelope_raises() -> None:
    with pytest.raises(TypeError, match="Patches builder or partial Envelope"):
        publish("room:1", object(), on_commit=False)


def test_publish_broker_failure_raises_and_owes_the_topic_a_number(
    memory_broker: MemoryBroker, monkeypatch: pytest.MonkeyPatch
) -> None:
    published = memory_broker.publish

    def fail_publish(topic: str, envelope: Envelope, *, gap: int = 0):
        raise RuntimeError

    first = published("room:1", Patches(None).refresh(zone="results").envelope())
    monkeypatch.setattr(memory_broker, "publish", fail_publish)
    patches = Patches(None).refresh(zone="results")
    with (
        SignalRecorder(message_published, publish_failed) as recorder,
        pytest.raises(RuntimeError),
    ):
        publish("room:1", patches, on_commit=False)
    assert recorder.events_for(message_published) == []
    [failed] = recorder.events_for(publish_failed)
    assert failed.kwargs["topic"] == "room:1"
    assert failed.kwargs["deferred"] is False
    assert isinstance(failed.kwargs["error"], RuntimeError)
    monkeypatch.setattr(memory_broker, "publish", published)
    assert publish("room:1", patches, on_commit=False).seq == first.seq + 2
    assert publish("room:1", patches, on_commit=False).seq == first.seq + 3


async def test_apublish_broker_failure_owes_the_topic_a_number(
    memory_broker: MemoryBroker, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail_publish(topic: str, envelope: Envelope, *, gap: int = 0):
        raise ConnectionError(gap)

    monkeypatch.setattr(memory_broker, "apublish", fail_publish)
    patches = Patches(None).refresh(zone="results")
    with SignalRecorder(publish_failed) as recorder:
        for _ in range(2):
            with pytest.raises(ConnectionError):
                await apublish("room:2", patches)
    assert [event.kwargs["error"].args for event in recorder] == [(0,), (1,)]
    monkeypatch.undo()
    assert (await apublish("room:2", patches)).seq == 1


@pytest.mark.django_db()
def test_publish_broker_failure_after_commit_is_logged(
    memory_broker: MemoryBroker,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail_publish(topic: str, envelope: Envelope, *, gap: int = 0):
        raise ConnectionError(topic)

    monkeypatch.setattr(memory_broker, "publish", fail_publish)
    with (
        caplog.at_level(logging.ERROR, logger="django.db.backends.base"),
        SignalRecorder(publish_failed) as recorder,
        TestCase.captureOnCommitCallbacks(execute=True),
        transaction.atomic(),
    ):
        publish("poll:down", Patches(None).refresh(zone="results"))
    assert "poll:down" in caplog.text
    [failed] = recorder.events_for(publish_failed)
    assert failed.kwargs["deferred"] is True
    assert delivery.gaps.take("poll:down") == 1


@pytest.mark.django_db(transaction=True)
def test_publish_broker_failure_in_autocommit_is_logged(
    memory_broker: MemoryBroker,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail_publish(topic: str, envelope: Envelope, *, gap: int = 0):
        raise ConnectionError(topic)

    monkeypatch.setattr(memory_broker, "publish", fail_publish)
    with caplog.at_level(logging.ERROR, logger="django.db.backends.base"):
        publish("poll:autocommit", Patches(None).refresh(zone="results"))
    assert "poll:autocommit" in caplog.text


def _broken_receiver(**kwargs: object) -> None:
    msg = "receiver failed"
    raise ValueError(msg)


@pytest.fixture()
def failing_receiver() -> Iterator[None]:
    message_published.connect(_broken_receiver, weak=False)
    yield
    message_published.disconnect(_broken_receiver)


def _logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == "next.realtime.signals"
    ]


@pytest.mark.usefixtures("failing_receiver")
def test_failing_receiver_leaves_publish_delivered_and_logged(
    memory_broker: MemoryBroker, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        memory_broker.subscribe(["room:1"], timeout=0.01) as messages,
        caplog.at_level("ERROR", "next.realtime.signals"),
    ):
        returned = publish("room:1", Patches(None).event("ping"), on_commit=False)
        assert next(messages) == returned
    (logged,) = _logged(caplog)
    assert "message_published" in logged
    assert "topic room:1" in logged


@pytest.mark.usefixtures("failing_receiver")
async def test_failing_receiver_leaves_apublish_returning_and_logged(
    memory_broker: MemoryBroker, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("ERROR", "next.realtime.signals"):
        message = await apublish("room:2", Patches(None).event("ping"))
    assert message.seq == 1
    (logged,) = _logged(caplog)
    assert "message_published" in logged
    assert "topic room:2" in logged


async def test_numbered_message_is_not_ephemeral(memory_broker: MemoryBroker) -> None:
    with SignalRecorder(message_published) as recorder:
        publish("room:3", Patches(None).event("ping"), on_commit=False)
        await apublish("room:3", Patches(None).event("ping"))
    assert [event.kwargs["ephemeral"] for event in recorder] == [False, False]


def test_presence_snapshot_is_ephemeral(memory_broker: MemoryBroker) -> None:
    with SignalRecorder(message_published) as recorder:
        announce(memory_broker, "room:4")
    (event,) = recorder
    assert event.kwargs["ephemeral"] is True
    assert event.kwargs["message"].numbered is False


def _message() -> Message:
    return Message("room:5", 1, Patches(None).refresh(zone="feed").envelope(), 0.0)


async def _async_event(message: Message) -> Patches:
    await asyncio.sleep(0)
    return Patches(None).event("room:seen", {"seq": message.seq})


async def _async_skip(_message: Message) -> None:
    await asyncio.sleep(0)


async def _async_failing(_message: Message) -> None:
    msg = "async transform failed"
    raise RuntimeError(msg)


class _AsyncCallable:
    async def __call__(self, message: Message) -> Patches:
        return await _async_event(message)


@pytest.mark.parametrize("transform", [_async_event, _AsyncCallable()])
async def test_an_async_transform_is_awaited_on_the_loop(transform: object) -> None:
    result = await outbox.atransformed(_message(), transform)
    assert result is not None
    assert result.envelope.ops[0].extras["name"] == "room:seen"
    assert threading.current_thread() is threading.main_thread()


async def test_an_async_transform_that_returns_none_skips_the_message() -> None:
    assert await outbox.atransformed(_message(), _async_skip) is None


async def test_a_failing_async_transform_skips_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level("ERROR", "next.realtime.outbox"):
        assert await outbox.atransformed(_message(), _async_failing) is None
    assert "Realtime transform failed on room:5 seq 1" in caplog.text


def test_a_sync_stream_runs_an_async_transform_to_completion() -> None:
    result = outbox.transformed(_message(), _async_event)
    assert result is not None
    assert result.envelope.ops[0].extras["name"] == "room:seen"
