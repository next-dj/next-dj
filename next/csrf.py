"""Where a page puts its CSRF token, the token endpoint, and the request render flags.

A token in the HTML sets the CSRF cookie, so a page a shared cache may store defers it.
"""

import enum
import importlib
import logging
from collections.abc import Callable
from typing import Final

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseNotAllowed,
    JsonResponse,
)
from django.middleware.csrf import CSRF_SESSION_KEY, get_token
from django.urls import (
    NoReverseMatch,
    get_resolver,
    get_script_prefix,
    get_urlconf,
    reverse,
)
from django.utils import translation
from django.utils.cache import add_never_cache_headers, patch_vary_headers

from next.caches import FRAMEWORK, BoundedCache, memo, pure_cache
from next.conf import next_framework_settings
from next.conf.sentinels import UNSET, Unset
from next.conf.shapes import alternatives, member, require
from next.diagnostics import FailureLog
from next.permissions.access import open_view
from next.requests import held_next, next_of
from next.site.headers import ROBOTS_HEADER
from next.utils import request_header
from next.wire import REQUEST_FLAG


logger = logging.getLogger(__name__)

_failures = FailureLog(logger)


CSRF_URL_NAME: Final = "csrf"
"""The name the token endpoint answers under in the `next` namespace."""

_HELD_META: Final = "CSRF_COOKIE"
_SENT_META: Final = "CSRF_COOKIE_NEEDS_UPDATE"
"""The `META` keys a token read sets, which no other module names.

Django documents neither, so `token_contract` checks them against `get_token`.
"""
_META_PREFIX: Final = "HTTP_"
_SAFE_METHODS: Final = ("GET", "HEAD")
_SAME_ORIGIN: Final = "same-origin"


class CsrfDelivery(enum.StrEnum):
    """Where a rendered page puts the CSRF token its forms and runtime post with.

    `AUTO` embeds it only where the render read a token or the page streams.
    """

    AUTO = "auto"
    EAGER = "eager"
    LAZY = "lazy"


delivery_mode: Final = member(CsrfDelivery)
"""Whether a `CSRF_DELIVERY` value names a delivery mode, which its check asks too."""


@memo(FRAMEWORK)
def csrf_delivery() -> CsrfDelivery:
    """Return the `CSRF_DELIVERY` setting, refusing a value that names no mode."""
    return CsrfDelivery(
        require(
            "NEXT_FRAMEWORK['CSRF_DELIVERY']",
            next_framework_settings.CSRF_DELIVERY,
            delivery_mode,
            alternatives(CsrfDelivery),
        )
    )


def defer_token(request: HttpRequest) -> None:
    """Keep the token out of the HTML of this render. The runtime fetches it instead."""
    next_of(request).csrf_deferred = True


def token_deferred(request: HttpRequest) -> bool:
    """Whether this render keeps the CSRF token out of its HTML."""
    held = held_next(request)
    return held is not None and held.csrf_deferred


type NonceResolver = Callable[[HttpRequest], object]


@pure_cache()
def django_nonce_getter() -> NonceResolver | None:
    """Return `get_nonce` of Django's CSP middleware, `None` before Django 6.0."""
    try:
        module = importlib.import_module("django.middleware.csp")
    except ImportError:
        return None
    getter: NonceResolver = module.get_nonce
    return getter


def memoised_nonce(request: HttpRequest) -> str | Unset | None:
    """Return the nonce memoised for `request`, `UNSET` before one was resolved."""
    held = held_next(request)
    return UNSET if held is None else held.nonce


def memoise_nonce(request: HttpRequest, nonce: str | None) -> None:
    """Memoise the nonce resolved for `request`, where `None` names no nonce."""
    next_of(request).nonce = nonce


def nonce_minted(request: HttpRequest) -> bool:
    """Return whether a nonce was generated for `request`, by a framework tag or not.

    Django's `LazyNonce` and the `csp_nonce` of django-csp are truthy once evaluated.
    """
    if isinstance(memoised_nonce(request), str) or getattr(request, "csp_nonce", None):
        return True
    getter = django_nonce_getter()
    return getter is not None and bool(getter(request))


def csrf_header_name() -> str | None:
    """Return the header `CSRF_HEADER_NAME` stands for, `None` where no header sets it.

    Django reads the token under that `META` key, and a header sets only `HTTP_` ones.
    """
    key = settings.CSRF_HEADER_NAME
    name = key.removeprefix(_META_PREFIX)
    if name == key or not name:
        return None
    return name.replace("_", "-").title()


def csrf_token_payload(request: HttpRequest) -> dict[str, str]:
    """Return the header name and a newly masked token, creating the secret if none."""
    header = csrf_header_name()
    token = get_token(request)
    return {"token": token} if header is None else {"header": header, "token": token}


@pure_cache()
def token_contract() -> str | None:
    """Return how `get_token` departs from the `META` keys read here, `None` if not.

    The privacy of a page in a shared cache follows the keys, so a rename must fail.
    """
    probe = HttpRequest()
    get_token(probe)
    meta = probe.META
    if isinstance(meta.get(_HELD_META), str) and meta.get(_SENT_META) is True:
        return None
    return (
        "django.middleware.csrf.get_token no longer sets META['CSRF_COOKIE'] and "
        "META['CSRF_COOKIE_NEEDS_UPDATE'], by which next.dj tells that a response "
        "shows a CSRF token, so a page with a token could reach a shared cache. "
        "Run a Django release next.dj supports."
    )


def require_token_contract() -> None:
    """Refuse to serve on a Django whose token state reads wrong, where no check ran."""
    problem = token_contract()
    if problem is not None:
        raise ImproperlyConfigured(problem)


def token_secret(request: HttpRequest) -> str | None:
    """Return the CSRF secret `request` holds, `None` before one was read or made."""
    secret: str | None = request.META.get(_HELD_META)
    return secret


def token_minted(request: HttpRequest) -> bool:
    """Whether a token was read on this request, so its response sets the cookie.

    `CsrfViewMiddleware` lowers the flag once it sent the cookie and keeps the key.
    """
    return _SENT_META in request.META


def seed_secret(request: HttpRequest) -> None:
    """Make the CSRF secret of `request` without asking its response to send it.

    A later token read raises the flag again, so only a response showing one sets it.
    """
    if _HELD_META not in request.META:
        get_token(request)
        del request.META[_SENT_META]


def carry_token(source: HttpRequest, target: HttpRequest) -> None:
    """Copy the token state of `source` to `target`, whose response sets the cookie."""
    held = source.META
    for key in (_HELD_META, _SENT_META):
        if key in held:
            target.META[key] = held[key]


_urls: Final[BoundedCache[tuple[str | None, str, str | None], tuple[object, str]]] = (
    BoundedCache(depends=(FRAMEWORK,))
)
"""The reversed endpoint per URLconf, script prefix and language, with its resolver.

`clear_url_caches()` drops the resolver whenever the routes change, so a held resolver
that is not the current one marks a stale address.
"""


def csrf_url() -> str:
    """Return the token endpoint, reversed once per URLconf, script prefix and language.

    Under a root `next.urls` there is no namespace, so `csrf_view` is addressed itself.
    """
    urlconf = get_urlconf()
    resolver = get_resolver(urlconf)
    key = (urlconf, get_script_prefix(), translation.get_language())
    held = _urls.get(key)
    if held is not None and held[0] is resolver:
        return held[1]
    try:
        url = reverse(f"next:{CSRF_URL_NAME}")
    except NoReverseMatch:
        url = reverse(csrf_view)
    _urls[key] = (resolver, url)
    return url


def _endpoint() -> dict[str, str] | None:
    """Return the payload naming the endpoint, `None` while it does not reverse.

    A cookie scripts may read is named too, so the client sends it before asking.
    """
    with _failures.guard(
        CSRF_URL_NAME,
        "The CSRF token endpoint does not reverse, so this page embeds its token "
        "instead of deferring it. Add path('', include('next.urls')) to "
        "ROOT_URLCONF.",
        catch=(NoReverseMatch,),
    ):
        header = csrf_header_name()
        url = csrf_url()
        payload = {"url": url} if header is None else {"header": header, "url": url}
        if not (settings.CSRF_COOKIE_HTTPONLY or settings.CSRF_USE_SESSIONS):
            payload["cookie"] = settings.CSRF_COOKIE_NAME
        return payload
    return None


def csrf_payload(request: HttpRequest) -> dict[str, str]:
    """Return the `$csrf` payload, the endpoint URL in place of a deferred token.

    When the endpoint is not routed the token is embedded instead, so forms still post.
    One request masks one token per secret, shared by its page and its envelope.
    """
    if token_deferred(request):
        endpoint = _endpoint()
        if endpoint is not None:
            return endpoint
    namespace = next_of(request)
    held = namespace.csrf_payload
    if held is not None and held[0] == token_secret(request):
        return held[1]
    payload = csrf_token_payload(request)
    namespace.csrf_payload = (token_secret(request), payload)
    return payload


def document_csrf(
    request: HttpRequest | None, *, streams: bool
) -> dict[str, str] | None:
    """Return the `$csrf` payload of a rendered page, `None` without a request.

    Under `AUTO` a page that minted no token names the endpoint, as Django sets the
    cookie only once a template reads one. A streamed page mints before its headers.
    """
    if request is None:
        return None
    if (
        not streams
        and csrf_delivery() is CsrfDelivery.AUTO
        and not token_minted(request)
    ):
        endpoint = _endpoint()
        if endpoint is not None:
            return endpoint
    return csrf_payload(request)


def secret_changed(request: HttpRequest) -> bool:
    """Whether the response sets a CSRF secret other than the one the request brought.

    Reading a token flags the cookie for renewal too, so the flag alone names no change.
    """
    if not request.META.get(_SENT_META):
        return False
    if settings.CSRF_USE_SESSIONS:
        brought = request.session.get(CSRF_SESSION_KEY)
    else:
        brought = request.COOKIES.get(settings.CSRF_COOKIE_NAME)
    return bool(brought != token_secret(request))


def _refusal(request: HttpRequest) -> HttpResponse | None:
    """Return the error response for a request that gets no token, else `None`."""
    if request.method not in _SAFE_METHODS:
        return HttpResponseNotAllowed(_SAFE_METHODS)
    if request_header(request, REQUEST_FLAG) != "1":
        return HttpResponseBadRequest(f"{REQUEST_FLAG}: 1 is required")
    fetch_site = request_header(request, "Sec-Fetch-Site")
    if fetch_site is not None and fetch_site != _SAME_ORIGIN:
        return HttpResponseForbidden("Only a same-origin request gets a token")
    return None


@open_view
def csrf_view(request: HttpRequest) -> HttpResponse:
    """Return a new token to the runtime of a page whose HTML carries none.

    The required custom header forces a CORS preflight, so no other origin reads it.
    """
    refusal = _refusal(request)
    response = JsonResponse(csrf_token_payload(request)) if refusal is None else refusal
    add_never_cache_headers(response)
    patch_vary_headers(response, ("Cookie",))
    response["X-Content-Type-Options"] = "nosniff"
    response["Cross-Origin-Resource-Policy"] = _SAME_ORIGIN
    response[ROBOTS_HEADER] = "noindex"
    return response


__all__ = [
    "CSRF_URL_NAME",
    "CsrfDelivery",
    "NonceResolver",
    "carry_token",
    "csrf_delivery",
    "csrf_header_name",
    "csrf_payload",
    "csrf_token_payload",
    "csrf_url",
    "csrf_view",
    "defer_token",
    "delivery_mode",
    "django_nonce_getter",
    "document_csrf",
    "memoise_nonce",
    "memoised_nonce",
    "nonce_minted",
    "require_token_contract",
    "secret_changed",
    "seed_secret",
    "token_contract",
    "token_deferred",
    "token_minted",
    "token_secret",
]
