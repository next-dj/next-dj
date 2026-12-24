"""The kind of one page request and the purpose its view renders for."""

from collections.abc import Callable
from pathlib import Path
from typing import Final

from django.http import HttpRequest

from next.lifecycle import lifecycle
from next.pages.access import page_access
from next.pages.protocol import page_protocol
from next.partial.headers import drop_intent, forget_intent, partial_intent
from next.requests import Purpose, RequestKind, mark_purpose


_SPECULATIVE: Final = "prefetch"

type Classify = Callable[[HttpRequest], RequestKind]
"""What tells the kind of one request to a page."""


def note_purpose(request: HttpRequest, route: RequestKind) -> None:
    """Set `request.next` to why the view renders, a browser prefetch a speculation."""
    if route is RequestKind.NAVIGATE:
        depth = partial_intent(request).prefetch
        if depth is not None:
            mark_purpose(request, Purpose.PREFETCH, depth)
        else:
            mark_purpose(request, Purpose.NAVIGATE)
    elif _SPECULATIVE in request.META.get("HTTP_SEC_PURPOSE", ""):
        mark_purpose(request, Purpose.SPECULATION)
    else:
        mark_purpose(request, Purpose.DOCUMENT)


def route_request(request: HttpRequest) -> RequestKind:
    """Return the kind of `request` the participants claim, its purpose noted.

    Without the partial switch, or with no claim, it is a page.
    """
    partial = partial_intent(request).partial
    route = lifecycle.kind(request) if partial else RequestKind.PAGE
    note_purpose(request, route)
    return route


def bare_request(request: HttpRequest) -> RequestKind:
    """Return `BARE` for any `request`, its protocol headers dropped."""
    drop_intent(request)
    note_purpose(request, RequestKind.BARE)
    return RequestKind.BARE


def forget_kind(request: HttpRequest) -> None:
    """Drop what a view noted on `request`, so `handler404` reads it as unrouted."""
    forget_intent(request)
    mark_purpose(request, Purpose.DOCUMENT)


def page_classifier(file_path: Path, *, settled: bool) -> Classify:
    """Return what tells the kind of a request to the page at `file_path`.

    A page is in or out of the protocol for good, unless its modules are not `settled`.
    Its access is read ahead of the choice then, which loads a `page.py` mended since.
    """
    if settled:
        return route_request if page_protocol(file_path) else bare_request

    def classify(request: HttpRequest) -> RequestKind:
        page_access(file_path)
        enabled = page_protocol(file_path)
        return route_request(request) if enabled else bare_request(request)

    return classify


__all__ = [
    "Classify",
    "bare_request",
    "forget_kind",
    "note_purpose",
    "page_classifier",
    "route_request",
]
