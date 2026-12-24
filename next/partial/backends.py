"""Pluggable protocol-backend contract and its JSON wire format implementation."""

import re
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, Final, TypeGuard, cast, override

from next.conf.shapes import require
from next.serializers import dumps, loads

from . import keys
from .envelope import Envelope
from .headers import CONTENT_TYPE
from .stream import StreamMeta, sse_event


if TYPE_CHECKING:
    from collections.abc import Mapping


_LINE_BREAK = re.compile(r"\r\n|\r|\n")

OPTIONS_WHERE: Final = "PARTIAL_BACKENDS OPTIONS"
"""How a report names the `OPTIONS` of a `PARTIAL_BACKENDS` entry."""


def options_valid(value: object) -> TypeGuard[dict[str, Any] | None]:
    """Whether `value` is a usable `OPTIONS` of an entry, a dict or None for none."""
    return value is None or isinstance(value, dict)


def _sse_data_event(name: str, data: dict[str, Any] | str) -> str:
    """Frame text as one `data:` line per line, and an object as compact JSON."""
    if not isinstance(data, str):
        return sse_event(name, data)
    lines = "".join(f"data: {line}\n" for line in _LINE_BREAK.split(data))
    return f"event: {name}\n{lines}\n"


def _stream_frame(envelope: "Envelope", meta: StreamMeta) -> dict[str, Any]:
    """Merge the stream metadata into the envelope's JSON object."""
    data = envelope.as_dict()
    data.update(meta.as_dict())
    return data


class PartialProtocolBackend(ABC):
    """Pluggable strategy for the wire format of patch envelopes.

    The constructor takes the whole `PARTIAL_BACKENDS` entry and exposes its OPTIONS.
    """

    content_type: str
    """MIME type of a serialized envelope, stamped on every patch response."""

    def __init__(self, config: "Mapping[str, Any] | None" = None) -> None:
        """Store the merged backend config and its options, refusing misfit options."""
        self._config: Mapping[str, Any] = config or {}
        options = self._config.get("OPTIONS")
        held = require(OPTIONS_WHERE, options, options_valid, "a dict or None")
        self._options: Mapping[str, Any] = {} if held is None else held

    @property
    def options(self) -> "Mapping[str, Any]":
        """Return the backend OPTIONS mapping from settings."""
        return self._options

    @abstractmethod
    def serialize_envelope(self, envelope: "Envelope") -> bytes:
        """Serialize one envelope for an HTTP response body."""

    @abstractmethod
    def stream_data(
        self, envelope: "Envelope", meta: StreamMeta
    ) -> dict[str, Any] | str:
        """Return one topic frame with its `meta`, a JSON object or the codec's text.

        A WebSocket sends it as is, and the SSE frame of the topic is built from it.
        """

    def sse_stream_event(self, envelope: "Envelope", meta: StreamMeta) -> str:
        """Serialize one topic frame as the `next-patches` event of its stream data."""
        return _sse_data_event(keys.SSE_PATCHES, self.stream_data(envelope, meta))

    def sse_hello(self, frame: "Mapping[str, object]") -> str:
        """Serialize a stream handshake control frame in the fixed JSON schema."""
        return sse_event(keys.SSE_HELLO, frame)

    def sse_skip(self, frame: "Mapping[str, object]") -> str:
        """Serialize a filtered-message acknowledgment in the fixed JSON schema."""
        return sse_event(keys.SSE_SKIP, frame)

    def sse_end(self, frame: "Mapping[str, object]") -> str:
        """Serialize the terminal stream frame in the fixed JSON schema."""
        return sse_event(keys.SSE_END, frame)

    @abstractmethod
    def deserialize_envelope(self, body: bytes) -> "Envelope":
        """Rebuild one envelope from a response body, the inverse of serializing.

        A reader parses a body through the backend that wrote it.
        """


class JsonPartialProtocolBackend(PartialProtocolBackend):
    """Serialize envelopes as compact JSON under the next.dj patch MIME type.

    The response body and the SSE data line carry the same JSON envelope.
    """

    content_type = CONTENT_TYPE

    @override
    def serialize_envelope(self, envelope: "Envelope") -> bytes:
        """Serialize one envelope for an HTTP response body."""
        return dumps(envelope.as_dict()).encode()

    @override
    def stream_data(
        self, envelope: "Envelope", meta: StreamMeta
    ) -> dict[str, Any] | str:
        """Return the envelope with its metadata, as JSON text under a custom MIME type.

        A custom MIME type keys its own client parse hook, which only reads text frames.
        """
        frame = _stream_frame(envelope, meta)
        if self.content_type != CONTENT_TYPE:
            return dumps(frame)
        return frame

    @override
    def deserialize_envelope(self, body: bytes) -> "Envelope":
        """Rebuild one envelope from a response body, refusing one no browser reads."""
        return Envelope.from_dict(cast("dict[str, Any]", loads(body.decode())))


__all__ = [
    "OPTIONS_WHERE",
    "JsonPartialProtocolBackend",
    "PartialProtocolBackend",
    "options_valid",
]
