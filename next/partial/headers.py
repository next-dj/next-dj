"""Partial-request headers, intent parsing, and Vary stamping."""

import enum
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from django.http import HttpResponse

from next.forms.uid import ORIGIN_HEADER as ORIGIN
from next.requests import PrefetchDepth, cross_site, mark_vary, next_of
from next.transactions.policy import SAFE_METHODS
from next.utils import meta_key, vary_on
from next.wire import REQUEST_FLAG, SEC_FETCH_SITE


if TYPE_CHECKING:
    from django.http import HttpRequest, HttpResponseBase


ZONE = "X-Next-Zone"
VALIDATE = "X-Next-Validate"
MERGE = "X-Next-Merge"
VERSION = "X-Next-Version"
PROTOCOL = "X-Next-Protocol"
REQUEST_ID = "X-Next-Request-Id"

SLUG: Final = re.compile(r"[A-Za-z0-9_-]+")
"""The ASCII name a zone or a pager takes, kept whole in a comma-joined header."""

CONTENT_TYPE = "application/vnd.next.patches+json"
ACCEPT = "application/vnd.next.patches+json, text/html;q=0.9"
STREAM_ACCEPT = "text/event-stream, application/json;q=0.9"
EVENT_STREAM = "text/event-stream"

BOUNDARY = "X-Next-Boundary"
STREAM = "X-Next-Stream"
"""The response header a `DEBUG` server names the delivery of a page by."""

BOUNDARIES = "X-Next-Boundaries"
"""The response header listing the boundaries a `DEBUG` page streams."""

NAVIGATE = "X-Next-Navigate"
LAYOUTS = "X-Next-Layouts"
PREFETCH = "X-Next-Prefetch"
ROUTER = "X-Next-Router"

# VALIDATE and REQUEST_ID never change the cached body, so not in Vary.
VARY_HEADERS: tuple[str, ...] = (
    REQUEST_FLAG,
    ZONE,
    MERGE,
    VERSION,
    BOUNDARY,
    NAVIGATE,
    LAYOUTS,
    PREFETCH,
)
STREAM_VARY: tuple[str, ...] = ("Accept",)

_REPRESENTATION: Final = frozenset(
    {
        "cache-control",
        "content-encoding",
        "content-length",
        "content-type",
        "etag",
        "expires",
        "last-modified",
        "vary",
    }
)
"""The headers that describe a body, which the envelope sent in its place replaces."""

_JSON = "application/json"
_RANKED = frozenset({EVENT_STREAM, _JSON})
PREFETCH_SHELL: Final = "1"
"""The `X-Next-Prefetch` value asking for the shell of a page, its jobs skipped."""

PREFETCH_FULL: Final = "full"
"""The `X-Next-Prefetch` value asking for the whole page, as a navigation would."""

_WIRE_DEPTHS: Final[dict[str, PrefetchDepth]] = {
    PREFETCH_SHELL: PrefetchDepth.SHELL,
    PREFETCH_FULL: PrefetchDepth.FULL,
}


class MergeMode(enum.StrEnum):
    """Merge intent of a paginating partial request."""

    APPEND = "append"
    PREPEND = "prepend"


@dataclass(frozen=True, slots=True)
class PartialIntent:
    """Parsed partial-request headers naming what the client asks for.

    `safe` and `cross_site` fill on any request, the rest only under `X-Next-Request`.
    `bare` names a request to a page outside the protocol, whose headers stay unread.
    """

    safe: bool = True
    cross_site: bool = False
    bare: bool = False
    partial: bool = False
    zones: tuple[str, ...] = ()
    validate_fields: tuple[str, ...] = ()
    merge: "MergeMode | None" = None
    version: str | None = None
    protocol: str | None = None
    request_id: str | None = None
    origin: str | None = None
    navigate: bool = False
    layouts: str | None = None
    prefetch: PrefetchDepth | None = None


def _verdicts(*, bare: bool) -> tuple[tuple[PartialIntent, ...], ...]:
    """Return the intent of every request without a switch, by method, then by site."""
    return tuple(
        tuple(
            PartialIntent(safe=safe, cross_site=foreign, bare=bare)
            for foreign in (False, True)
        )
        for safe in (False, True)
    )


# Every field is immutable, so non-partial requests share one instance per verdict.
_NOT_PARTIAL: Final = _verdicts(bare=False)
_BARE: Final = _verdicts(bare=True)


def split_names(raw: str | None) -> tuple[str, ...]:
    """Split a comma-separated header value into trimmed non-empty names."""
    if not raw:
        return ()
    return tuple(stripped for name in raw.split(",") if (stripped := name.strip()))


def _parse_merge(raw: str | None) -> "MergeMode | None":
    """Return the merge mode named by the header value, if recognised."""
    if not raw:
        return None
    try:
        return MergeMode(raw.strip())
    except ValueError:
        return None


_FLAG_KEY: Final = meta_key(REQUEST_FLAG)
_NAVIGATE_KEY: Final = meta_key(NAVIGATE)
_ZONE_KEY: Final = meta_key(ZONE)
_PREFETCH_KEY: Final = meta_key(PREFETCH)
_ORIGIN_KEY: Final = meta_key(ORIGIN)
_VALIDATE_KEY: Final = meta_key(VALIDATE)
_MERGE_KEY: Final = meta_key(MERGE)
_VERSION_KEY: Final = meta_key(VERSION)
_PROTOCOL_KEY: Final = meta_key(PROTOCOL)
_REQUEST_ID_KEY: Final = meta_key(REQUEST_ID)
_LAYOUTS_KEY: Final = meta_key(LAYOUTS)


def _plain_intent(request: "HttpRequest") -> PartialIntent:
    """Return the shared intent of a request that carries no partial switch."""
    return _NOT_PARTIAL[request.method in SAFE_METHODS][cross_site(request)]


def _parse_intent(request: "HttpRequest") -> PartialIntent:
    """Parse the partial-request headers of a request into an intent."""
    meta = request.META
    plain = _plain_intent(request)
    if meta.get(_FLAG_KEY) != "1":
        return plain
    navigate = meta.get(_NAVIGATE_KEY) == "1"
    zones = split_names(meta.get(_ZONE_KEY))
    wire = meta.get(_PREFETCH_KEY) if navigate or zones else None
    depth = _WIRE_DEPTHS.get(wire) if wire is not None else None
    return PartialIntent(
        safe=plain.safe,
        cross_site=plain.cross_site,
        partial=True,
        zones=zones,
        validate_fields=split_names(meta.get(_VALIDATE_KEY)),
        merge=_parse_merge(meta.get(_MERGE_KEY)),
        version=meta.get(_VERSION_KEY),
        protocol=meta.get(_PROTOCOL_KEY),
        request_id=meta.get(_REQUEST_ID_KEY),
        origin=meta.get(_ORIGIN_KEY),
        navigate=navigate,
        layouts=meta.get(_LAYOUTS_KEY) if navigate else None,
        prefetch=PrefetchDepth.FULL if zones and depth is not None else depth,
    )


def partial_intent(request: "HttpRequest") -> PartialIntent:
    """Return the partial intent of the request, memoised on the request."""
    namespace = next_of(request)
    cached = namespace.intent
    if cached is not None:
        return cached
    intent = _parse_intent(request)
    namespace.intent = intent
    return intent


def in_layer(request: "HttpRequest") -> bool:
    """Return True when the request was sent from inside a layer.

    Asking makes the response to a safe request vary on `X-Next-Origin`, True or False.
    """
    intent = partial_intent(request)
    if intent.safe and not intent.bare:
        mark_vary(request, ORIGIN)
    return intent.origin is not None and not intent.navigate


def drop_intent(request: "HttpRequest") -> None:
    """Keep the intent of a plain request, whatever `X-Next-*` headers it carries."""
    safe = request.method in SAFE_METHODS
    next_of(request).intent = _BARE[safe][cross_site(request)]


def forget_intent(request: "HttpRequest") -> None:
    """Drop the intent kept on the request, so the next reader parses its headers."""
    next_of(request).intent = None


def is_partial_request(request: "HttpRequest") -> bool:
    """Return True when the request asks for a partial response."""
    return partial_intent(request).partial


def carried[R: HttpResponse](sent: R, replaced: "HttpResponseBase") -> R:
    """Return `sent` with the headers and the cookies of the response it replaces."""
    for name, value in replaced.items():
        if name.lower() not in _REPRESENTATION:
            sent[name] = value
    sent.cookies.update(replaced.cookies)
    return sent


def carried_redirect[R: HttpResponse](sent: R, redirect: "HttpResponseBase") -> R:
    """Return `sent` with all `redirect` carried but its target, both `Vary` joined."""
    vary_on(sent, split_names(redirect.get("Vary")))
    carried(sent, redirect)
    del sent["Location"]
    return sent


def set_partial_vary(response: "HttpResponseBase") -> None:
    """Add the partial Vary headers so shared caches stay unpoisoned."""
    vary_on(response, VARY_HEADERS)


def set_stream_vary(response: "HttpResponseBase") -> None:
    """Add `Accept` to Vary, as a partial `GET` answers a stream or JSON by it."""
    vary_on(response, STREAM_VARY)


def _quality(params: list[str]) -> float:
    """Return the `q` parameter of one media range, `1` when absent, `0` unreadable."""
    for param in params:
        name, _, value = param.partition("=")
        if name.strip().lower() == "q":
            try:
                quality = float(value.strip())
            except ValueError:
                return 0.0
            return quality if 0 <= quality <= 1 else 0.0
    return 1.0


def accepts_event_stream(request: "HttpRequest") -> bool:
    """Whether `Accept` ranks `text/event-stream` above zero and no lower than JSON.

    A wildcard range accepts nothing here, as only a client with a stream reader asks.
    """
    accept = request.META.get("HTTP_ACCEPT", "").lower()
    if EVENT_STREAM not in accept:
        return False
    qualities: dict[str, float] = {}
    for media_range in accept.split(","):
        media, *params = media_range.split(";")
        name = media.strip()
        if name in _RANKED and name not in qualities:
            qualities[name] = _quality(params)
    stream = qualities.get(EVENT_STREAM, 0.0)
    return stream > 0 and stream >= qualities.get(_JSON, 0.0)


__all__ = [
    "ACCEPT",
    "BOUNDARY",
    "CONTENT_TYPE",
    "EVENT_STREAM",
    "LAYOUTS",
    "NAVIGATE",
    "ORIGIN",
    "PREFETCH",
    "REQUEST_FLAG",
    "ROUTER",
    "SEC_FETCH_SITE",
    "SLUG",
    "STREAM_ACCEPT",
    "STREAM_VARY",
    "VARY_HEADERS",
    "MergeMode",
    "PartialIntent",
    "accepts_event_stream",
    "carried",
    "carried_redirect",
    "drop_intent",
    "forget_intent",
    "in_layer",
    "is_partial_request",
    "partial_intent",
    "set_partial_vary",
    "set_stream_vary",
    "split_names",
]
