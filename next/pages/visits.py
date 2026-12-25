"""The request a handler would build for a bodiless GET visit of a page URL."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from io import BytesIO
from types import FunctionType
from typing import TYPE_CHECKING, Any, Final

from django.core.handlers.asgi import ASGIRequest
from django.core.handlers.wsgi import WSGIRequest
from django.urls import get_script_prefix
from django.utils.encoding import iri_to_uri

from next.caches import pure_cache
from next.csrf import carry_token
from next.deps.cache import bind_dep_cache
from next.requests import NEXT_ATTR, fork_next, next_of
from next.utils import decode_url_path


if TYPE_CHECKING:
    from django.http import HttpRequest
    from django.urls import ResolverMatch


_LINE_META: Final = frozenset(
    {"REQUEST_METHOD", "QUERY_STRING", "PATH_INFO", "SCRIPT_NAME"}
)
_BODY_META: Final = frozenset({"CONTENT_TYPE", "CONTENT_LENGTH"})
_BODY_HEADERS: Final = frozenset({b"content-type", b"content-length"})
_DROPPED_META: Final = _BODY_META | {"SCRIPT_URL", "REDIRECT_URL"}
_PARSED: Final = frozenset({"_body", "_post", "_files"})
"""What a request keeps of its parsed body, set lazily and declared on no class."""


@dataclass(frozen=True, slots=True)
class Visit:
    """The URL a page is visited at, `None` for the path of the request, and its match.

    Two are equal by their URL alone, as each resolve makes a match of its own.
    """

    url: str | None
    match: "ResolverMatch | None" = field(default=None, compare=False)


def visit_request(
    request: "HttpRequest", url: str | None, match: "ResolverMatch | None" = None
) -> "HttpRequest":
    """Return the request a handler would build for a bodiless GET visit of `url`.

    What middleware attached to `request` rides along, Django's own state is rebuilt.
    The visit takes `match` as given, since resolving `url` is up to the caller.
    """
    raw, _, query = (url or "").partition("?")
    path = decode_url_path(raw) if raw else request.path
    if not query.isascii():
        query = iri_to_uri(query)
    if isinstance(request, ASGIRequest):
        visit: HttpRequest = _scope_visit(request, path, query)
    else:
        kind = type(request) if isinstance(request, WSGIRequest) else WSGIRequest
        visit = kind(_environ(request, path, query))
    attached = _attached(request, visit)
    vars(visit).update(attached, resolver_match=match)
    fork_next(request, visit)
    return visit


def hand_back(visit: "HttpRequest", request: "HttpRequest") -> None:
    """Copy onto `request` what a render of `visit` marked for the response it sends.

    A token the render read sets the CSRF cookie of that response through `META`.
    """
    next_of(request).adopt(next_of(visit))
    carry_token(visit, request)


def opened(request: "HttpRequest", visit: Visit) -> "HttpRequest":
    """Return the request of `visit` for one page render, over a cache of its own."""
    built = visit_request(request, visit.url, visit.match)
    bind_dep_cache(built, {})
    return built


@contextmanager
def visiting(request: "HttpRequest", visit: Visit) -> Iterator["HttpRequest"]:
    """Yield the request of `visit`, over the live cache and handed back on exit."""
    built = visit_request(request, visit.url, visit.match)
    try:
        yield built
    finally:
        hand_back(built, request)


@contextmanager
def render_visit(request: "HttpRequest", visit: Visit) -> Iterator["HttpRequest"]:
    """Yield the request one page render of `visit` reads, handed back on exit."""
    built = opened(request, visit)
    try:
        yield built
    finally:
        hand_back(built, request)


def _environ(request: "HttpRequest", path: str, query: str) -> dict[str, Any]:
    """Return the WSGI environ of a GET of `path`, the rest as `request` holds it.

    A request no handler built is visited as a WSGI one, under its own scheme.
    """
    environ = dict(request.META)
    for key in _DROPPED_META:
        environ.pop(key, None)
    script, info = _mount(path)
    environ["REQUEST_METHOD"] = "GET"
    environ["QUERY_STRING"] = query
    environ["SCRIPT_NAME"] = _wsgi(script)
    environ["PATH_INFO"] = _wsgi(info)
    environ["wsgi.input"] = BytesIO()
    if "wsgi.url_scheme" not in environ:
        environ["wsgi.url_scheme"] = request.scheme
    return environ


def _scope_visit(request: ASGIRequest, path: str, query: str) -> ASGIRequest:
    """Return the ASGI request of a GET of `path` over a scope of its own.

    A handler reads `META` from the scope alone, so what middleware wrote is restored.
    """
    scope = request.scope
    visited = {
        **scope,
        "method": "GET",
        "path": path,
        "query_string": query.encode(),
        "headers": [
            header for header in scope["headers"] if header[0] not in _BODY_HEADERS
        ],
    }
    visited.pop("raw_path", None)
    visit = type(request)(visited, BytesIO())
    visit.META.update(
        (key, value)
        for key, value in request.META.items()
        if key not in _LINE_META and key not in _BODY_META
    )
    return visit


def _attached(request: "HttpRequest", visit: "HttpRequest") -> dict[str, object]:
    """Return what middleware set on `request`, less the names `visit` derives."""
    kind: type = type(visit)
    owned, rebuilt = _owned(kind), vars(visit)
    return {
        name: value
        for name, value in vars(request).items()
        if name not in owned and name not in rebuilt
    }


def _mount(path: str) -> tuple[str, str]:
    """Return the script name and path info `path` splits into under the mount."""
    prefix = get_script_prefix()
    if prefix != "/" and path.startswith(prefix):
        return prefix, "/" + path.removeprefix(prefix)
    return "", path


def _wsgi(text: str) -> str:
    """Return `text` as a WSGI string, its UTF-8 bytes read as ISO-8859-1."""
    return text.encode().decode("iso-8859-1")


@pure_cache()
def _owned(kind: type) -> frozenset[str]:
    """Return the instance names the request class `kind` derives by itself.

    A plain method is left out, so one a middleware patched on the instance rides.
    """
    declared = {
        name
        for klass in kind.__mro__
        for name, value in vars(klass).items()
        if not isinstance(value, FunctionType)
    }
    return frozenset(declared | _PARSED | {NEXT_ATTR})


__all__ = ["Visit", "hand_back", "opened", "render_visit", "visit_request", "visiting"]
