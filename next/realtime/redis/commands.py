"""The Redis commands of a topic, each written once for a sync and an async client."""

import math
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from operator import methodcaller
from typing import Any

from next.realtime.messages import Message, Position
from next.realtime.replay import INCOMPLETE, Replay, replay_after

from .codec import decode_message, encode_body, encode_unnumbered
from .scripts import PUBLISH, REPLAY


@dataclass(frozen=True, slots=True)
class ScriptCall[T]:
    """One call of a Lua script and how its reply reads."""

    lua: str
    keys: list[str]
    args: list[str]
    parse: Callable[[Any], T]


@dataclass(frozen=True, slots=True)
class MethodCall[T]:
    """One call of a client method, which routes and counts it, and its reply."""

    send: Callable[[Any], Any]
    parse: Callable[[Any], T]


type Call[T] = ScriptCall[T] | MethodCall[T]


def milliseconds(seconds: float) -> str:
    """Return a TTL as the whole milliseconds a script adds to the Redis clock."""
    return str(max(1, math.ceil(seconds * 1000)))


def publication(
    keys: list[str], channel: str, message: Message, window: tuple[str, str], gap: int
) -> ScriptCall[Message]:
    """Assign `message` the next position, log it and publish it in one script.

    `window` holds the size of the log and the milliseconds the log and sequence live.
    """

    def parse(row: Sequence[str]) -> Message:
        seq, epoch = row
        return replace(message, seq=int(seq), epoch=epoch)

    args = [channel, encode_body(message), secrets.token_hex(8), *window, str(gap)]
    return ScriptCall(PUBLISH, keys, args, parse)


def fan_out(channel: str, message: Message) -> MethodCall[Message]:
    """Publish an unnumbered `message` on its channel alone."""
    send = methodcaller("publish", channel, encode_unnumbered(message))
    return MethodCall(send, lambda _count: message)


def position(key: str) -> MethodCall[Position]:
    """Read the sequence and the epoch of a topic."""

    def parse(row: Sequence[str | None]) -> Position:
        seq, epoch = row
        return Position(epoch or "", int(seq or 0))

    return MethodCall(methodcaller("hmget", key, "seq", "epoch"), parse)


def missed(keys: list[str], after: Position) -> ScriptCall[Replay]:
    """Read the position and only the tail of the log a cursor missed."""

    def parse(row: Sequence[Any]) -> Replay:
        seq, epoch, complete, *logged = row
        if not complete:
            return INCOMPLETE
        found = [
            message
            for message in (decode_message(payload) for payload in reversed(logged))
            if message is not None
        ]
        return replay_after(after, Position(epoch, int(seq)), found)

    return ScriptCall(REPLAY, keys, [after.epoch, str(after.seq)], parse)


__all__ = [
    "Call",
    "MethodCall",
    "ScriptCall",
    "fan_out",
    "milliseconds",
    "missed",
    "position",
    "publication",
]
