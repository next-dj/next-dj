"""The frames of a Redis channel and log, lines a script joins without editing JSON.

JSON escapes a line feed, so a frame splits back into the lines it was joined from.
"""

import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any, Final, cast

from next.realtime.messages import Message
from next.realtime.roster import Member, Presence, decode_member, snapshot_message
from next.serializers import loads


logger = logging.getLogger(__name__)

_PRESENCE: Final = "presence"


def _dumped(value: Mapping[str, object]) -> str:
    """Return the compact JSON of one line."""
    return json.dumps(value, separators=(",", ":"))


def encode_body(message: Message) -> str:
    """Return the line of a message a script puts under the position it assigns."""
    return _dumped(
        {
            "topic": message.topic,
            "envelope": message.envelope.as_dict(),
            "published_at": message.published_at,
        }
    )


def encode_unnumbered(message: Message) -> str:
    """Return the whole frame of a message that carries no position."""
    return f"0\n\n{encode_body(message)}"


def encode_presence_head(topic: str, version: str, published_at: float) -> str:
    """Return the lines of a presence frame above the count and members."""
    head = _dumped({"topic": topic, "version": version, "published_at": published_at})
    return f"{_PRESENCE}\n{head}\n"


def decode_message(payload: object) -> Message | None:
    """Decode one published frame, logging and skipping one that is no strict JSON."""
    try:
        return _decoded(payload)
    except (KeyError, TypeError, ValueError):
        logger.warning("Skipped a malformed realtime message from Redis.")
        return None


def _decoded(payload: object) -> Message:
    """Decode a frame by its first line, raising for one no broker wrote."""
    if not isinstance(payload, str):
        msg = "A Redis frame is text."
        raise TypeError(msg)
    first, second, rest = payload.split("\n", 2)
    if first == _PRESENCE:
        return _decoded_presence(_line(second), rest.split("\n"))
    body = _line(rest)
    seq = int(first)
    position = {"seq": seq, "epoch": second} if seq else {}
    return Message.from_dict({**body, **position})


def _line(text: str) -> Mapping[str, object]:
    """Read one line as `_dumped` wrote it, a value of another type failing later."""
    return cast("Mapping[str, object]", loads(text))


def _decoded_presence(head: Mapping[str, object], row: Sequence[str]) -> Message:
    """Build the message of a snapshot from its head and the row under it."""
    topic, version = head["topic"], head["version"]
    published_at = head["published_at"]
    if not (
        isinstance(topic, str)
        and isinstance(version, str)
        and isinstance(published_at, int | float)
    ):
        msg = "A presence frame needs a string topic and version and a numeric time."
        raise TypeError(msg)
    return snapshot_message(topic, decode_presence(row), published_at, version)


def decode_presence(row: Sequence[Any]) -> Presence:
    """Decode the count and the stored members a snapshot script returned."""
    return Presence(int(row[0]), _members(row[1:]))


def _members(payloads: Sequence[Any]) -> tuple[Member, ...]:
    """Decode the stored members in one call, one by one when any row is malformed."""
    try:
        decoded = cast("list[Any]", loads(f"[{','.join(payloads)}]"))
    except (TypeError, ValueError):
        decoded = []
    if len(decoded) == len(payloads) and all(isinstance(m, dict) for m in decoded):
        return tuple(decoded)
    return tuple(
        member
        for member in (decode_member(payload) for payload in payloads)
        if member is not None
    )


__all__ = [
    "decode_message",
    "decode_presence",
    "encode_body",
    "encode_presence_head",
    "encode_unnumbered",
]
