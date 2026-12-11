"""The sites a page lets frame it, as `frame-ancestors` in place of `X-Frame-Options`.

The CSP middleware of the project builds the header, so the site policy stays whole.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final, TypeGuard

from django.conf import settings
from django.http import HttpRequest
from django.http.response import HttpResponseBase
from django.utils.module_loading import import_string
from django.views.decorators.clickjacking import xframe_options_exempt

from next.utils import middleware_installed


DIRECTIVE: Final = "frame-ancestors"
"""The CSP directive a `frame_ancestors` declaration sets."""

CSP_HEADER: Final = "Content-Security-Policy"
"""The header a page carries its directive in when no CSP middleware runs."""

_NONE: Final = "'none'"
_SOURCE: Final = re.compile(r"[\x21-\x2b\x2d-\x3a\x3c-\x7e]+")
_SHAPE: Final = "expected a list of frame-ancestors sources such as \"'self'\""

type ViewDecorator = Callable[
    [Callable[[HttpRequest], HttpResponseBase]],
    Callable[[HttpRequest], HttpResponseBase],
]


@dataclass(frozen=True, slots=True)
class _Override:
    """A CSP middleware and the decorator that sets the policy of one view for it.

    `whole` marks a decorator that takes the whole site policy, not the directive alone.
    """

    middleware: str
    decorator: str
    whole: bool


_OVERRIDES: Final = (
    _Override(
        "django.middleware.csp.ContentSecurityPolicyMiddleware",
        "django.views.decorators.csp.csp_override",
        whole=True,
    ),
    _Override(
        "csp.middleware.CSPMiddleware", "csp.decorators.csp_replace", whole=False
    ),
)


def _is_source(value: object) -> TypeGuard[str]:
    """Whether `value` is one source expression of a CSP source list."""
    return isinstance(value, str) and _SOURCE.fullmatch(value) is not None


def frame_problems(value: object) -> list[str]:
    """Return the problems that keep a `frame_ancestors` declaration from being sent."""
    if value is None:
        return []
    if isinstance(value, str) or not isinstance(value, Sequence):
        return [_SHAPE]
    return [
        f"{source!r} is not a frame-ancestors source"
        for source in value
        if not _is_source(source)
    ]


def frame_sources(value: object) -> tuple[str, ...] | None:
    """Return the sources a valid `frame_ancestors` names, `None` for no declaration."""
    if isinstance(value, str) or not isinstance(value, Sequence):
        return None
    sources = tuple(source for source in value if _is_source(source))
    return sources if len(sources) == len(value) else None


def _decorate(
    decorator: ViewDecorator, response: HttpResponseBase, request: HttpRequest
) -> None:
    """Mark `response` the way `decorator` marks the response of a view it wraps."""

    def view(request: HttpRequest) -> HttpResponseBase:
        del request
        return response

    decorator(view)(request)


def allow_framing(
    response: HttpResponseBase, request: HttpRequest, sources: tuple[str, ...]
) -> None:
    """Let the sites of `sources` frame `response`, exempt from `X-Frame-Options`.

    An empty `sources` lets no site frame it, the same as `'none'`.
    """
    _decorate(xframe_options_exempt, response, request)
    listed = list(sources) or [_NONE]
    delivered = False
    for override in _OVERRIDES:
        if not middleware_installed(override.middleware):
            continue
        site = getattr(settings, "SECURE_CSP", None) if override.whole else None
        config = {**(site or {}), DIRECTIVE: listed}
        _decorate(import_string(override.decorator)(config), response, request)
        delivered = True
    if not delivered:
        response.headers.setdefault(CSP_HEADER, f"{DIRECTIVE} {' '.join(listed)}")


__all__ = [
    "CSP_HEADER",
    "DIRECTIVE",
    "ViewDecorator",
    "allow_framing",
    "frame_problems",
    "frame_sources",
]
