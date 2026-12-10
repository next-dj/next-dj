"""Subscriber transforms and the frames a loop's streams share for each message.

A transform sees the message alone, so each loop runs it once per message.
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import NamedTuple, cast

from asgiref.sync import async_to_sync

from next.caches import FORK, BoundedCache, WeakCache
from next.introspect import is_async_callable
from next.partial.backends import PartialProtocolBackend
from next.partial.envelope import Envelope
from next.partial.headers import partial_intent
from next.partial.patches import Patches

from .errors import TopicPayloadError
from .frames import SharedFrame, shared_patches, skip
from .messages import Message
from .pool import worker_pool
from .roster import counted


logger = logging.getLogger(__name__)

_ALLOWED_OPS = frozenset({"refresh", "event", "toast", "remove"})
_TRANSFORM_FAILED = "Realtime transform failed on %s seq %s, skipping it"
_RECENT = 1024

type Transform = Callable[[Message], object]
type _AsyncTransform = Callable[[Message], Awaitable[object]]


def prepare(patches: object) -> Envelope:
    """Build an envelope, stamp request echo metadata, and validate its wire form."""
    if isinstance(patches, Patches):
        envelope = patches.envelope()
        if envelope.request_id is None and patches.request is not None:
            request_id = partial_intent(patches.request).request_id
            if request_id is not None:
                envelope = replace(envelope, request_id=request_id)
    elif isinstance(patches, Envelope):
        envelope = patches
    else:
        msg = "publish() requires a Patches builder or partial Envelope."
        raise TypeError(msg)
    return _validate_topic_payload(envelope)


def _validate_topic_payload(envelope: Envelope) -> Envelope:
    """Validate and detach JSON data before deferred publication can retain it."""
    if envelope.assets:
        reason = "assets are not allowed"
        raise TopicPayloadError(reason)
    if envelope.form is not None:
        reason = "form metadata is not allowed"
        raise TopicPayloadError(reason)
    if envelope.csrf is not None:
        reason = "CSRF metadata is not allowed"
        raise TopicPayloadError(reason)
    for patch in envelope.ops:
        if patch.op not in _ALLOWED_OPS:
            reason = f"patch operation {patch.op!r} is not allowed"
            raise TopicPayloadError(reason)
        if patch.html is not None:
            reason = f"patch operation {patch.op!r} carries HTML"
            raise TopicPayloadError(reason)
    try:
        snapshot = json.loads(json.dumps(envelope.as_dict(), allow_nan=False))
    except (TypeError, ValueError) as exc:
        reason = "the envelope is not JSON serializable"
        raise TopicPayloadError(reason) from exc
    return Envelope.from_dict(snapshot)


def _applied(message: Message, result: object) -> Message | None:
    """Return the message carrying a transform result, None for a skip."""
    return None if result is None else replace(message, envelope=prepare(result))


def transformed(message: Message, transform: Transform) -> Message | None:
    """Return the message a subscriber transform makes of it, None for a skip.

    A transform that raises or returns an unsafe payload skips the message it failed on.
    """
    try:
        if is_async_callable(transform):
            result = async_to_sync(cast("_AsyncTransform", transform))(message)
        else:
            result = transform(message)
        return _applied(message, result)
    except Exception:
        logger.exception(_TRANSFORM_FAILED, message.topic, message.seq)
        return None


async def atransformed(message: Message, transform: Transform) -> Message | None:
    """Return the transformed message, awaiting an async transform on the event loop.

    A sync transform runs on the worker pool, so it never blocks the loop.
    """
    if not is_async_callable(transform):
        return await worker_pool.run(transformed, message, transform)
    try:
        result = await cast("_AsyncTransform", transform)(message)
        return _applied(message, result)
    except Exception:
        logger.exception(_TRANSFORM_FAILED, message.topic, message.seq)
        return None


class View(NamedTuple):
    """How one subscriber sees a message, its transform and whether it identifies."""

    backend: PartialProtocolBackend
    transform: Transform | None
    identified: bool


class _Held(NamedTuple):
    """A message and its frame or the encoding task, pinned so its id stays its own."""

    message: Message
    frame: "SharedFrame | asyncio.Task[SharedFrame]"


class Outbox:
    """The frames of a loop's recent messages, one per transform and presence view."""

    __slots__ = ("__weakref__", "_frames")

    def __init__(self) -> None:
        """Start empty, keeping the frames of the most recent messages."""
        self._frames: BoundedCache[tuple[int, View], _Held] = BoundedCache(
            _RECENT, depends=()
        )

    async def frame(
        self, message: Message, view: View, server_time: Callable[[], int]
    ) -> SharedFrame:
        """Return the frame a subscriber sends for `message`, encoded once per view.

        Subscribers share one transform task, and a view with none encodes inline.
        """
        key = (id(message), view)
        try:
            held = self._frames.get(key)
        except TypeError:
            return await _encoded(message, view, server_time)
        if held is not None and held.message is message:
            frame = held.frame
        elif message.seq and view.transform is not None:
            frame = asyncio.ensure_future(_encoded(message, view, server_time))
            frame.add_done_callback(_retrieved)
            self._frames[key] = _Held(message, frame)
        else:
            frame = _plain(message, view, server_time())
            self._frames[key] = _Held(message, frame)
        if isinstance(frame, SharedFrame):
            return frame
        return await asyncio.shield(frame)


def _retrieved(task: "asyncio.Task[SharedFrame]") -> None:
    """Mark a failed encoding as seen, as every subscriber awaiting it re-raises it."""
    if not task.cancelled():
        task.exception()


async def _encoded(
    message: Message, view: View, server_time: Callable[[], int]
) -> SharedFrame:
    """Transform a numbered message, cut its presence members, encode it."""
    if message.seq and view.transform is not None:
        result = await atransformed(message, view.transform)
        if result is None:
            return SharedFrame(skip(message))
        message = result
    return _plain(message, view, server_time())


def _plain(message: Message, view: View, server_time: int) -> SharedFrame:
    """Cut the presence members a view hides from `message`, then encode it."""
    if not view.identified:
        message = counted(message)
    return shared_patches(message, view.backend, server_time=server_time)


_OUTBOXES: WeakCache[asyncio.AbstractEventLoop, Outbox] = WeakCache(depends=(FORK,))


def outbox() -> Outbox:
    """Return the outbox of the running event loop, built on first use."""
    loop = asyncio.get_running_loop()
    held = _OUTBOXES.get(loop)
    if held is None:
        held = _OUTBOXES[loop] = Outbox()
    return held


__all__ = [
    "Outbox",
    "Transform",
    "View",
    "atransformed",
    "outbox",
    "prepare",
    "transformed",
]
