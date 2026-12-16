"""Publish subscriber-safe patch envelopes to realtime topics and read who is there."""

import logging
from collections.abc import Callable
from typing import Literal, overload

from next import transactions
from next.caches import FORK, FRAMEWORK, lock
from next.partial.envelope import Envelope
from next.partial.patches import Patches

from .backends import BrokerBackend
from .lifecycle import apublished, log_failures, published
from .manager import broker_manager, current_broker
from .messages import Message, validate_topic
from .outbox import prepare
from .roster import Presence, presence_broker
from .signals import publish_failed


logger = logging.getLogger(__name__)


class Gaps:
    """The numbers each topic owes its subscribers for publishes that failed here.

    The next publish from this process skips them, so subscribers see a gap and resync.
    """

    __slots__ = ("_lock", "_owed")

    def __init__(self) -> None:
        """Start owing nothing."""
        self._lock = lock()
        self._owed: dict[str, int] = {}

    def take(self, topic: str) -> int:
        """Return and clear the numbers a topic owes."""
        with self._lock:
            return self._owed.pop(topic, 0)

    def owe(self, topic: str, count: int) -> None:
        """Record `count` numbers a topic owes, added to any it owed already."""
        with self._lock:
            self._owed[topic] = self._owed.get(topic, 0) + count

    def forget(self) -> None:
        """Owe nothing, as a forked child or once the broker's streams start over."""
        self._lock = lock()
        self._owed = {}


gaps = Gaps()
FORK.attach(gaps.forget)
FRAMEWORK.attach(gaps.forget)


def _failed(
    topic: str, envelope: Envelope, owed: int, error: Exception, *, deferred: bool
) -> None:
    """Owe a failed publish to the topic and send `publish_failed`."""
    gaps.owe(topic, owed + 1)
    responses = publish_failed.send_robust(
        sender=BrokerBackend,
        topic=topic,
        envelope=envelope,
        error=error,
        deferred=deferred,
    )
    log_failures("publish_failed", responses, "topic", topic)


def _publish_now(topic: str, envelope: Envelope, *, deferred: bool) -> Message:
    """Publish once, send `message_published` after the broker accepts it, return it.

    A failure owes the topic a number and sends `publish_failed` before it raises.
    """
    owed = gaps.take(topic)
    try:
        backend = broker_manager.get()
        message = backend.publish(topic, envelope, gap=owed)
    except Exception as error:
        _failed(topic, envelope, owed, error, deferred=deferred)
        raise
    return published(backend, message)


def _deferred(topic: str, envelope: Envelope) -> Callable[[], None]:
    """Build a commit callback whose qualname names the topic in Django's error log.

    Django 5.2 reads the qualname of a robust callback without a fallback.
    """

    def deliver() -> None:
        _publish_now(topic, envelope, deferred=True)

    deliver.__qualname__ = f"publish({topic!r})"
    return deliver


@overload
def publish(
    topic: str,
    patches: Patches | Envelope,
    *,
    on_commit: Literal[False],
    using: str | None = None,
) -> Message: ...


@overload
def publish(
    topic: str,
    patches: Patches | Envelope,
    *,
    on_commit: bool = True,
    using: str | None = None,
) -> Message | None: ...


def publish(
    topic: str,
    patches: Patches | Envelope,
    *,
    on_commit: bool = True,
    using: str | None = None,
) -> Message | None:
    """Publish safe patch instructions and return the message, None once deferred.

    A deferred broker failure is logged by Django instead of failing a committed write.
    """
    validated_topic = validate_topic(topic)
    envelope = prepare(patches)
    if not on_commit:
        return _publish_now(validated_topic, envelope, deferred=False)
    transactions.on_commit(
        _deferred(validated_topic, envelope), using=using, robust=True
    )
    return None


async def apublish(topic: str, patches: Patches | Envelope) -> Message:
    """Publish safe patch instructions through the broker's async API."""
    validated_topic = validate_topic(topic)
    envelope = prepare(patches)
    owed = gaps.take(validated_topic)
    try:
        backend = await current_broker()
        message = await backend.apublish(validated_topic, envelope, gap=owed)
    except Exception as error:
        _failed(validated_topic, envelope, owed, error, deferred=False)
        raise
    return await apublished(backend, message)


def presence(topic: str) -> Presence:
    """Return the attendance snapshot of a topic, refusing a broker without presence."""
    broker = presence_broker(broker_manager.get())
    return broker.presence(validate_topic(topic))


async def apresence(topic: str) -> Presence:
    """Return the attendance snapshot of a topic through the broker's async API."""
    broker = presence_broker(await current_broker())
    return await broker.apresence(validate_topic(topic))


__all__ = ["Gaps", "apresence", "apublish", "gaps", "presence", "publish"]
