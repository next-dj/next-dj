"""The part the partial protocol takes in the requests a page answers.

It claims a zone request and serves its envelope, opens the stream block a navigation
fills, and turns off the layer pass of a document that opens no layer.
"""

from __future__ import annotations

from contextlib import nullcontext
from functools import partial
from typing import TYPE_CHECKING, Final

from next.intercept import intercepts
from next.lifecycle import Gate, Share
from next.pages.boundaries import Caught
from next.pages.manager.bodies import BodyResolution
from next.requests import PrefetchDepth, RequestKind, depth_of

from .headers import partial_intent
from .intercept import served_page
from .layers import layer_links
from .stream import Streamable, streamable
from .view import plain_zone_response, zone_response


if TYPE_CHECKING:
    from contextlib import AbstractContextManager
    from contextvars import Token
    from types import TracebackType

    from django.http import HttpRequest
    from django.http.response import HttpResponseBase
    from django.template import Template

    from next.lifecycle import Claiming, PageCall, PageFacts


NAME: Final = "partial"
_CLOSED: Final[AbstractContextManager[None]] = nullcontext()


def stream_of(call: PageCall) -> Streamable | None:
    """Return the stream block a navigation render left, `None` when none opened."""
    held = call.held.get(NAME)
    return held if isinstance(held, Streamable) else None


class _Streaming:
    """The stream block of one navigation, kept on its call for the router to read."""

    __slots__ = ("_call", "_inner")

    def __init__(self, call: PageCall) -> None:
        """Open no block for a shell-deep prefetch, which never streams."""
        self._call = call
        shallow = depth_of(call.request) is PrefetchDepth.SHELL
        self._inner = _CLOSED if shallow else streamable(call.request)

    def __enter__(self) -> None:
        """Enter the stream block and keep it on the call."""
        self._call.held[NAME] = self._inner.__enter__()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None:
        """Leave the stream block."""
        return self._inner.__exit__(exc_type, exc, traceback)


class _Unlayered:
    """The block turning the layer pass off for a render that opens no layer."""

    __slots__ = ("_token",)

    def __init__(self, _call: PageCall) -> None:
        """Hold nothing until the render opens the block."""

    def __enter__(self) -> None:
        """Turn the pass off for the render inside."""
        self._token: Token[bool] = layer_links.set(False)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Turn it back, whatever the render did."""
        layer_links.reset(self._token)


def _zone(
    template: Template | None, call: PageCall, *, links: bool
) -> HttpResponseBase:
    """Serve the zones a request names, straight from `template` when nothing guards.

    A body `render()` resolved, an intercept or a page boundary takes the full path.
    """
    request, file_path = call.request, call.file_path
    intent = partial_intent(request)
    if template is not None and not intercepts.of(file_path):
        return plain_zone_response(
            file_path,
            intent,
            request,
            dict(call.kwargs),
            template,
            origin=links,
            dep_cache=call.dep_cache,
        )
    body = call.body
    return zone_response(
        call,
        dynamic_body=isinstance(body, BodyResolution) and body.dynamic,
        caught=body if isinstance(body, Caught) else None,
    )


def _claimed(request: HttpRequest) -> RequestKind | None:
    """Return `ZONE` for a partial request that names zones."""
    return RequestKind.ZONE if partial_intent(request).zones else None


def _picked(call: PageCall) -> None:
    """Name the intercept serving a safe zone read as the page the admission asks.

    The pick renders nothing, and an unsafe request keeps its page, never an intercept.
    """
    request = call.request
    if partial_intent(request).safe:
        call.served = served_page(request, call.file_path)


_ZONE_GATE: Final = Gate(pick=_picked)


class PartialParticipant:
    """The partial protocol's part in the requests a page answers."""

    name = NAME

    def claim(self) -> Claiming:
        """Return the claim of a zone request."""
        return _claimed

    def gate(self, kind: RequestKind) -> Gate | None:
        """Return the gate picking the page that serves a zone request."""
        return _ZONE_GATE if kind is RequestKind.ZONE else None

    def share(self, facts: PageFacts) -> Share | None:
        """Return the zone serve, the navigation stream block or the layer block."""
        kind = facts.kind
        if kind is RequestKind.ZONE:
            plain = facts.template if facts.plain else None
            return Share(serve=partial(_zone, plain, links=facts.links))
        if kind is RequestKind.NAVIGATE:
            return Share(block=_Streaming)
        unlayered = facts.plain and not facts.layers
        if kind is RequestKind.BARE or (kind is RequestKind.PAGE and unlayered):
            return Share(block=_Unlayered)
        return None


__all__ = ["NAME", "PartialParticipant", "stream_of"]
