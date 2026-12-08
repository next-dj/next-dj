"""The site identity that `NEXT_FRAMEWORK["SITE"]` declares, read once per reload."""

import enum
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Literal, TypeGuard
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.sites.requests import RequestSite
from django.contrib.sites.shortcuts import get_current_site
from django.core.exceptions import ImproperlyConfigured, ObjectDoesNotExist
from django.http import HttpRequest
from django.http.request import split_domain_port
from django.utils.functional import Promise

from next.caches import FRAMEWORK, memo, pure_cache
from next.conf.defaults import AUTO, DEFAULTS
from next.conf.imports import import_callable
from next.conf.scopes import scope_setting
from next.conf.sentinels import UNSET
from next.conf.settings import fail_loudly
from next.diagnostics import FailureLog, type_name
from next.introspect import describe_callable
from next.requests import next_of
from next.utils import WEB_SCHEMES

from .errors import SiteOriginError


SITE_KEYS: Final = frozenset(DEFAULTS["SITE"])
"""The keys a `NEXT_FRAMEWORK["SITE"]` mapping may carry."""

_URL_SETTING: Final = "NEXT_FRAMEWORK['SITE']['URL']"
_INDEXABLE_SETTING: Final = "NEXT_FRAMEWORK['SITE']['INDEXABLE']"

_ROOT_PATHS: Final = frozenset({"", "/"})

type SiteUrlRule = Callable[[HttpRequest | None], object]
type IndexableRule = bool | Callable[[HttpRequest | None], object]

logger = logging.getLogger(__name__)
_failures = FailureLog(logger)


class _Failed(enum.Enum):
    """The marker for a callable `URL` that raised or returned no valid origin."""

    FAILED = enum.auto()


type DeclaredOrigin = tuple[str, str] | Literal[_Failed.FAILED] | None
"""The origin a `URL` rule declares, `FAILED` for a callable that raised or erred."""


@dataclass(frozen=True, slots=True)
class SiteConfig:
    """The `SITE` scope, read once, a value outside its shape refusing the read.

    `indexable` is `None` for the `"auto"` rule, which reads `DEBUG` on every call.
    """

    url: str | SiteUrlRule | None = None
    name: str | Promise | None = None
    indexable: IndexableRule | None = None


def is_url_literal(value: str) -> bool:
    """Whether a `URL` string is an address, not the dotted path of a callable."""
    return "://" in value


@pure_cache(256)
def url_origin(value: str) -> tuple[str, str] | None:
    """Return the scheme and the host of an http or https origin, else `None`.

    A path, query, fragment or credentials would leak into every built URL.
    """
    try:
        parts = urlsplit(value)
        # `port` is parsed on access and raises `ValueError` when out of range.
        _port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme not in WEB_SCHEMES
        or not parts.netloc
        or parts.username is not None
        or parts.password is not None
        or not split_domain_port(parts.netloc)[0]
        or parts.path not in _ROOT_PATHS
        or parts.query
        or parts.fragment
    ):
        return None
    return parts.scheme, parts.netloc


def url_rule(value: object) -> str | SiteUrlRule | None:
    """Return the `URL` rule a setting value names, `None` for an unusable value.

    The system check calls this function too, so both read every value the same way.
    """
    if isinstance(value, str):
        if is_url_literal(value):
            return value if url_origin(value) is not None else None
        return import_callable(value) if value else None
    return value if callable(value) else None


def url_usable(value: object) -> TypeGuard[str | SiteUrlRule | None]:
    """Whether a `URL` value is `None` or names a rule `url_rule` reads."""
    return value is None or url_rule(value) is not None


def name_usable(value: object) -> TypeGuard[str | Promise | None]:
    """Whether a `NAME` value is `None` or the site name as text."""
    return value is None or isinstance(value, str | Promise)


def indexable_usable(value: object) -> TypeGuard[IndexableRule | Literal["auto"]]:
    """Whether an `INDEXABLE` value is `"auto"`, a bool or a callable."""
    return value == AUTO or isinstance(value, bool) or callable(value)


@memo(FRAMEWORK)
def site_config() -> SiteConfig:
    """Return the site identity read from the settings, memoised until a reload."""
    url = scope_setting(
        "SITE",
        "URL",
        url_usable,
        "None, an http or https origin with no path, a callable taking the request, "
        "or the dotted path of one",
    )
    indexable = scope_setting(
        "SITE", "INDEXABLE", indexable_usable, "'auto', a bool, or a callable"
    )
    return SiteConfig(
        url=None if url is None else url_rule(url),
        name=scope_setting("SITE", "NAME", name_usable, "None or the name as text"),
        indexable=None if indexable == AUTO else indexable,
    )


def forget_site_config(**kwargs: object) -> None:
    """Drop the memoised site identity, so a settings reload takes effect."""
    site_config.cache_clear()


def _answered_origin(rule: SiteUrlRule, request: HttpRequest | None) -> DeclaredOrigin:
    """Return the origin a callable `URL` answers, `None` when it answers `None`."""
    guard = _failures.guard(
        ("URL", "raised"),
        "%s %s raised %s, so the request has no declared origin and the SEO routes "
        "answer 503. Make it answer an http or https origin, or None to fall back to "
        "the request host.",
        _URL_SETTING,
        describe_callable(rule),
        detail=type_name,
    )
    with guard:
        value = rule(request)
    if guard.failed:
        return _Failed.FAILED
    if value is None:
        return None
    origin = url_origin(value) if isinstance(value, str) else None
    if origin is not None:
        return origin
    message = (
        f"{_URL_SETTING} {describe_callable(rule)} answered {value!r}, which is not an "
        "http or https origin, so the SEO routes answer 503. Answer an origin with no "
        "path like 'https://acme.example', or None to fall back to the request host."
    )
    if fail_loudly():
        raise ImproperlyConfigured(message)
    _failures.warn(("URL", "answer"), message)
    return _Failed.FAILED


def _declared_origin(request: HttpRequest | None) -> DeclaredOrigin:
    """Return the origin the `URL` rule answers, `None` for no rule or no origin.

    A callable is called once per request, and its answer is held on the request.
    """
    rule = site_config().url
    if rule is None:
        return None
    if isinstance(rule, str):
        return url_origin(rule)
    if request is None:
        return _answered_origin(rule, None)
    namespace = next_of(request)
    held = namespace.site_declared
    if held is UNSET:
        held = namespace.site_declared = _answered_origin(rule, request)
    return held


def site_url(request: HttpRequest | None = None) -> str | None:
    """Return the origin the site URL declares, `None` when it declares none.

    A callable `URL` answers per request, so one process can serve several tenants.
    """
    origin = _declared_origin(request)
    return f"{origin[0]}://{origin[1]}" if isinstance(origin, tuple) else None


def site_url_failed(request: HttpRequest | None) -> bool:
    """Whether a callable `URL` raised or answered no origin for `request`.

    A page then falls back to the request host, and the SEO routes answer 503.
    """
    return _declared_origin(request) is _Failed.FAILED


def _current_domain(request: HttpRequest) -> str:
    """Return the domain of the current site, or the request host when no row matches.

    Without `SITE_ID` a host missing from the sites table raises, which is no 500.
    """
    try:
        return str(get_current_site(request).domain)
    except ObjectDoesNotExist:
        return RequestSite(request).domain


def site_origin(request: HttpRequest | None) -> tuple[str, str]:
    """Return the scheme and the host every absolute URL of one request is built on.

    The site URL takes precedence, then the sites row of `request`, then its `Host`.
    """
    if request is None:
        declared = _declared_origin(None)
        if not isinstance(declared, tuple):
            raise SiteOriginError
        return declared
    namespace = next_of(request)
    held = namespace.site_origin
    if held is not None:
        return held
    declared = _declared_origin(request)
    origin = (
        declared
        if isinstance(declared, tuple)
        else (request.scheme or "https", _current_domain(request))
    )
    namespace.site_origin = origin
    return origin


def site_indexable(request: HttpRequest | None = None) -> bool:
    """Whether search engines may index the site, the answer every robots output reads.

    A callable is called once per request, and one that raises closes the site.
    """
    rule = site_config().indexable
    if rule is None:
        return not settings.DEBUG
    if isinstance(rule, bool):
        return rule
    if request is None:
        return _answered_indexable(rule, None)
    namespace = next_of(request)
    held = namespace.site_indexable
    if held is UNSET:
        held = namespace.site_indexable = _answered_indexable(rule, request)
    return held


def _answered_indexable(
    rule: Callable[[HttpRequest | None], object], request: HttpRequest | None
) -> bool:
    """Return the answer of a callable `INDEXABLE`, `False` when it raises.

    It also runs in `RobotsHeaderMiddleware`, so even an `Http404` is contained.
    """
    with _failures.guard(
        "INDEXABLE",
        "%s %s raised, so the site reads as closed to search and every response "
        "carries noindex. Make it answer a bool for a request and for None.",
        _INDEXABLE_SETTING,
        describe_callable(rule),
        pass_through=(),
    ):
        return bool(rule(request))
    return False


def debug_closed() -> bool:
    """Whether only `DEBUG` closes the site, under the `"auto"` rule of `INDEXABLE`."""
    return site_config().indexable is None and bool(settings.DEBUG)


def site_closed_to_crawlers(request: HttpRequest | None) -> bool:
    """Whether the SEO routes serve the closed documents for `request`.

    A site closed only by `DEBUG` still serves its own documents, under noindex.
    """
    return not site_indexable(request) and not debug_closed()


def indexable_without_request() -> bool:
    """Whether the site reads as open where no request exists, as in a system check.

    A callable rule is not called there and reads as open, so every check runs.
    """
    rule = site_config().indexable
    if rule is None:
        return not settings.DEBUG
    return rule if isinstance(rule, bool) else True


def url_declared_per_request() -> bool:
    """Whether a callable `URL` answers the origin, so none exists outside a request."""
    return callable(site_config().url)


__all__ = [
    "SITE_KEYS",
    "DeclaredOrigin",
    "SiteConfig",
    "debug_closed",
    "forget_site_config",
    "indexable_usable",
    "indexable_without_request",
    "is_url_literal",
    "name_usable",
    "site_closed_to_crawlers",
    "site_config",
    "site_indexable",
    "site_origin",
    "site_url",
    "site_url_failed",
    "url_declared_per_request",
    "url_origin",
    "url_rule",
    "url_usable",
]
