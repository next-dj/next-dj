"""The form page a POST names and the return page it sends its user back to."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final

from django.urls import Resolver404, get_script_prefix, resolve

from next.conf.sentinels import UNSET
from next.deps import RESERVED_KEYS
from next.pages.visits import Visit
from next.requests import next_of
from next.urlconfs import in_protocol
from next.utils import decode_url_path, meta_key, redirect_or_fallback

from .uid import (
    ORIGIN_HEADER,
    URL_NAME_FORM_ACTION,
    is_path_only,
    posted_origin_path,
    validated_origin_path,
)


if TYPE_CHECKING:
    from django.http import HttpRequest, HttpResponseRedirect
    from django.urls import ResolverMatch


_ORIGIN_KEY: Final = meta_key(ORIGIN_HEADER)


@dataclass(frozen=True, slots=True)
class OriginMatch:
    """Resolved identity of the page named by a same-site origin URL."""

    page_path: "Path | None"
    url_kwargs: dict[str, object]
    origin: str
    resolved: "ResolverMatch | None" = field(default=None, compare=False, repr=False)
    """The match of the URLconf, which a visit of the origin carries as its own."""

    @property
    def path(self) -> str:
        """Return the origin URL without its query string.

        Callers treating it as a page address, like the wizard step URL, need the path.
        """
        return self.origin.partition("?")[0]

    @property
    def visit(self) -> Visit:
        """Return the visit of the origin URL."""
        return Visit(self.origin, self.resolved)


def filter_reserved_url_kwargs(url_kwargs: dict[str, object]) -> dict[str, object]:
    """Drop keys that collide with DI names, which only a hand-mounted route can carry.

    The file router refuses those names in a segment, so its pages never hold one.
    """
    return {k: v for k, v in url_kwargs.items() if k not in RESERVED_KEYS}


def _page_path_from_view(view: object) -> "Path | None":
    """Return the `next_page_path` attribute of a resolved view, if any."""
    raw = getattr(view, "next_page_path", None)
    if isinstance(raw, Path):
        return raw
    if isinstance(raw, str):
        return Path(raw)
    return None


def resolve_url_to_match(
    url: str, request: "HttpRequest", *, filter_reserved: bool = True
) -> "OriginMatch | None":
    """Resolve a same-site URL against the URLconf to a page identity.

    The path decodes like `request.path`, refused when it decodes protocol-relative. A
    page outside the protocol gives `None`, as an address no route matches does.
    """
    path = decode_url_path(url.partition("?")[0])
    if not is_path_only(path):
        return None
    prefix = get_script_prefix()
    if prefix != "/" and path.startswith(prefix):
        path = "/" + path.removeprefix(prefix)
    try:
        match = resolve(path, urlconf=getattr(request, "urlconf", None))
    except Resolver404:
        return None
    if not in_protocol(match.func):
        return None
    kwargs = dict(match.kwargs)
    return OriginMatch(
        page_path=_page_path_from_view(match.func),
        url_kwargs=filter_reserved_url_kwargs(kwargs) if filter_reserved else kwargs,
        origin=url,
        resolved=match,
    )


def resolve_url_to_page(url: str, request: "HttpRequest") -> "Path | None":
    """Resolve a URL to the page path of the view that serves it.

    A URL resolving to a view without `next_page_path`, or not resolving, gives None.
    """
    match = resolve_url_to_match(url, request)
    return match.page_path if match is not None else None


def _posted_match(request: "HttpRequest") -> "OriginMatch | None":
    """Resolve the posted origin field against the URLconf."""
    origin = posted_origin_path(request)
    if origin is None:
        return None
    return resolve_url_to_match(origin, request)


def form_origin(request: "HttpRequest") -> "OriginMatch | None":
    """Return the match of the page that rendered the posted form, memoised.

    Access, the re-render, the wizard and `get_initial` read it, never the return page.
    """
    namespace = next_of(request)
    cached = namespace.origin_match
    if cached is not UNSET:
        return cached
    match = _posted_match(request)
    namespace.origin_match = match
    return match


def visit_of(match: "OriginMatch | None") -> Visit:
    """Return the visit of `match`, one keeping the path of the request without it."""
    return Visit(None) if match is None else match.visit


def return_path(request: "HttpRequest") -> str | None:
    """Return the same-site path a POST sends its user back to, `None` for any other.

    A layer names its host in `X-Next-Origin`, unread for a page outside the protocol.
    """
    if request.method != "POST":
        return None
    match = request.resolver_match
    header = None
    if match is None or in_protocol(match.func):
        header = validated_origin_path(request.META.get(_ORIGIN_KEY))
    return header or posted_origin_path(request)


def redirect_back(
    request: "HttpRequest", fallback: str = "/"
) -> "HttpResponseRedirect":
    """Redirect to the return page of the POST, or to `fallback` without one."""
    return redirect_or_fallback(return_path(request) or fallback, fallback)


def url_kwargs_for_request(request: "HttpRequest") -> dict[str, object]:
    """Return the URL kwargs of the page the request renders or re-renders."""
    match = request.resolver_match
    if match is not None and match.url_name == URL_NAME_FORM_ACTION:
        origin_match = form_origin(request)
        return dict(origin_match.url_kwargs) if origin_match is not None else {}
    if match is not None and match.kwargs:
        return filter_reserved_url_kwargs(dict(match.kwargs))
    if request.method == "POST":
        origin_match = form_origin(request)
        if origin_match is not None:
            return dict(origin_match.url_kwargs)
    return {}


__all__ = [
    "OriginMatch",
    "filter_reserved_url_kwargs",
    "form_origin",
    "redirect_back",
    "resolve_url_to_match",
    "resolve_url_to_page",
    "return_path",
    "url_kwargs_for_request",
    "visit_of",
]
