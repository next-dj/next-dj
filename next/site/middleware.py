"""The middleware that sets the robots header on responses outside the framework."""

from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from inspect import iscoroutinefunction, markcoroutinefunction
from typing import ClassVar, cast

from asgiref.sync import sync_to_async
from django.conf import settings
from django.http import HttpRequest
from django.http.response import HttpResponseBase

from next.caches import SETTINGS

from .config import site_config, site_indexable
from .headers import CLOSED_ROBOTS, ROBOTS_HEADER


type GetResponse = Callable[
    [HttpRequest], HttpResponseBase | Awaitable[HttpResponseBase]
]


@dataclass(frozen=True, slots=True)
class _Rule:
    """The `INDEXABLE` rule read at one settings version, `None` for a callable one."""

    version: int
    closed: bool | None


def _settled() -> _Rule:
    """Read the `INDEXABLE` rule, settled to a bool unless it answers per request."""
    version = SETTINGS.version
    rule = site_config().indexable
    if callable(rule):
        return _Rule(version, None)
    indexable = not settings.DEBUG if rule is None else rule
    return _Rule(version, not indexable)


class RobotsHeaderMiddleware:
    """Stamp `X-Robots-Tag: noindex, nofollow` on every response of a closed site.

    Pages and framework routes set it below 400. This adds errors, admin, API, media.
    """

    sync_capable: ClassVar[bool] = True
    async_capable: ClassVar[bool] = True

    def __init__(self, get_response: GetResponse) -> None:
        """Keep the next handler, follow its mode and settle the rule once."""
        self.get_response = get_response
        self.async_mode = iscoroutinefunction(get_response)
        if self.async_mode:
            markcoroutinefunction(self)
        self._rule = _settled()

    def _current(self) -> _Rule:
        """Return the settled rule, read again once a setting moved."""
        rule = self._rule
        if rule.version != SETTINGS.version:
            rule = self._rule = _settled()
        return rule

    def __call__(
        self, request: HttpRequest
    ) -> HttpResponseBase | Coroutine[None, None, HttpResponseBase]:
        """Return the stamped response, a coroutine under an async handler."""
        if self.async_mode:
            return self.__acall__(request)
        response = cast("HttpResponseBase", self.get_response(request))
        closed = self._current().closed
        if closed is None:
            closed = not site_indexable(request)
        return _stamped(response, closed=closed)

    async def __acall__(self, request: HttpRequest) -> HttpResponseBase:
        """Return the stamped response, a callable rule asked off the event loop."""
        response = await cast("Awaitable[HttpResponseBase]", self.get_response(request))
        closed = self._current().closed
        if closed is None:
            closed = not await sync_to_async(site_indexable)(request)
        return _stamped(response, closed=closed)


def _stamped(response: HttpResponseBase, *, closed: bool) -> HttpResponseBase:
    """Return `response`, its robots header overwritten when the site is closed."""
    if closed:
        response[ROBOTS_HEADER] = CLOSED_ROBOTS
    return response


__all__ = ["RobotsHeaderMiddleware"]
