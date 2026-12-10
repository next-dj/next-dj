"""The one module that reads the private surface of a Django `path()` or `re_path()`.

The trie resolver tells a translated route and an exact endpoint by it, checked here.
"""

from typing import Final, Protocol, cast

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.urls.resolvers import RegexPattern, RoutePattern
from django.utils.functional import Promise, lazy
from django.utils.translation import get_language

from next.caches import pure_cache


_PROBE: Final = "probe/"
_PROBE_REGEX: Final = r"^probe/$"
_CONVERTED: Final = "probe/<int:at>"
_END: Final = r"\Z"


class _Routed(Protocol):
    """The attribute of `RoutePattern` the Django stubs leave out."""

    _route: object


class _Regexed(Protocol):
    """The attribute of `RegexPattern` the Django stubs leave out."""

    _regex: object


def raw_route(pattern: RoutePattern) -> object:
    """Return the route `pattern` was built from, a lazy one still unread."""
    return cast("_Routed", pattern)._route  # noqa: SLF001


def raw_regex(pattern: RegexPattern) -> object:
    """Return the regex `pattern` was built from, a lazy one still unread."""
    return cast("_Regexed", pattern)._regex  # noqa: SLF001


def translated_route(pattern: RoutePattern | RegexPattern) -> bool:
    """Return whether `pattern` reads per language, as Django tells it."""
    if isinstance(pattern, RoutePattern):
        return not isinstance(raw_route(pattern), str)
    return not isinstance(raw_regex(pattern), str)


def route_language(*, translated: bool) -> str | None:
    """Return the language routes read in, `None` while none of them is translated.

    The trie index and the client route table key on it, so both read one language.
    """
    if not translated:
        return None
    return get_language() if settings.USE_I18N else settings.LANGUAGE_CODE


def anchored_end(pattern: RoutePattern) -> bool:
    """Return whether the regex of `pattern` matches its route to the end of a path."""
    return pattern.regex.pattern.endswith(_END)


def _kept(plain: object, deferred: object, probe: str) -> bool:
    """Whether a plain `probe` reads back as the very `str` and a lazy one unread."""
    return type(plain) is str and plain == probe and isinstance(deferred, Promise)


@pure_cache()
def raw_contract() -> str | None:
    """Return how the raw route departs from the one read here, `None` if not."""
    try:
        plain = raw_route(RoutePattern(_PROBE))
        deferred = raw_route(RoutePattern(lazy(str, str)(_PROBE)))
    except AttributeError:
        pass
    else:
        if _kept(plain, deferred, _PROBE):
            return None
    return (
        "django.urls.resolvers.RoutePattern no longer keeps its route as `_route`, by "
        "which next.dj tells a translated route from a plain one, so the trie resolver "
        "could serve one language the routes of another. Run a Django release next.dj "
        "supports."
    )


@pure_cache()
def regex_contract() -> str | None:
    """Return how the raw regex departs from the one read here, `None` if not."""
    try:
        plain = raw_regex(RegexPattern(_PROBE_REGEX))
        deferred = raw_regex(RegexPattern(lazy(str, str)(_PROBE_REGEX)))
    except AttributeError:
        pass
    else:
        if _kept(plain, deferred, _PROBE_REGEX):
            return None
    return (
        "django.urls.resolvers.RegexPattern no longer keeps its regex as `_regex`, by "
        "which next.dj tells a translated `re_path()` from a plain one, so the trie "
        "resolver and the client route table could read one language for another. "
        "Run a Django release next.dj supports."
    )


@pure_cache()
def end_contract() -> str | None:
    """Return how an endpoint regex departs from the end anchor read here, if so."""
    endpoint = anchored_end(RoutePattern(_CONVERTED, is_endpoint=True))
    prefix = anchored_end(RoutePattern(_CONVERTED, is_endpoint=False))
    if endpoint and not prefix:
        return None
    return (
        "django.urls.resolvers.RoutePattern no longer ends the regex of an endpoint "
        "with `\\Z`, by which next.dj tells an exact route from a prefix, so the trie "
        "resolver would try every converter route on each request. Run a Django "
        "release next.dj supports."
    )


def require_route_contract() -> None:
    """Refuse to index routes on a Django whose routes read wrong."""
    problem = raw_contract() or regex_contract() or end_contract()
    if problem is not None:
        raise ImproperlyConfigured(problem)


__all__ = [
    "anchored_end",
    "end_contract",
    "raw_contract",
    "raw_regex",
    "raw_route",
    "regex_contract",
    "require_route_contract",
    "route_language",
    "translated_route",
]
