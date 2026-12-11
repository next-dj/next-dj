"""The next.dj middleware, the shared cache guard and the response compression."""

from __future__ import annotations

from inspect import iscoroutinefunction, markcoroutinefunction
from typing import TYPE_CHECKING, ClassVar, cast

from next.compression.manager import acompress_response, compress_response
from next.csrf import require_token_contract
from next.pages.responses import settle_shared_cache


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Coroutine

    from django.http import HttpRequest
    from django.http.response import HttpResponseBase

    type GetResponse = Callable[
        [HttpRequest], HttpResponseBase | Awaitable[HttpResponseBase]
    ]


class SharedCacheGuardMiddleware:
    """Decide on the final response whether a shared cache may store it.

    List it first in `MIDDLEWARE`, with only `UpdateCacheMiddleware` above it.
    """

    sync_capable: ClassVar[bool] = True
    async_capable: ClassVar[bool] = True

    def __init__(self, get_response: GetResponse) -> None:
        """Keep the next handler and follow its mode, once the token state reads."""
        require_token_contract()
        self.get_response = get_response
        self.async_mode = iscoroutinefunction(get_response)
        if self.async_mode:
            markcoroutinefunction(self)

    def __call__(
        self, request: HttpRequest
    ) -> HttpResponseBase | Coroutine[None, None, HttpResponseBase]:
        """Return the settled response, a coroutine under an async handler."""
        if self.async_mode:
            return self.__acall__(request)
        response = cast("HttpResponseBase", self.get_response(request))
        return self.settle(request, response)

    async def __acall__(self, request: HttpRequest) -> HttpResponseBase:
        """Return the settled response of an async handler."""
        response = await cast("Awaitable[HttpResponseBase]", self.get_response(request))
        return self.settle(request, response)

    def settle(
        self, request: HttpRequest, response: HttpResponseBase
    ) -> HttpResponseBase:
        """Return `response`, shared only where nothing on it follows the visitor.

        A subclass that marks more responses personal does so before calling this.
        """
        settle_shared_cache(request, response)
        return response


class CompressionMiddleware:
    """Encode every response in the coding the client accepts and the settings allow.

    List it below `SecurityMiddleware`, above every middleware that reads the body.
    """

    sync_capable: ClassVar[bool] = True
    async_capable: ClassVar[bool] = True

    def __init__(self, get_response: GetResponse) -> None:
        """Keep the next handler and follow its mode, sync or async."""
        self.get_response = get_response
        self.async_mode = iscoroutinefunction(get_response)
        if self.async_mode:
            markcoroutinefunction(self)

    def __call__(
        self, request: HttpRequest
    ) -> HttpResponseBase | Coroutine[None, None, HttpResponseBase]:
        """Return the compressed response, a coroutine under an async handler."""
        if self.async_mode:
            return self.__acall__(request)
        response = cast("HttpResponseBase", self.get_response(request))
        return compress_response(request, response)

    async def __acall__(self, request: HttpRequest) -> HttpResponseBase:
        """Return the compressed response, a large body compressed off the loop."""
        response = await cast("Awaitable[HttpResponseBase]", self.get_response(request))
        return await acompress_response(request, response)


__all__ = ["CompressionMiddleware", "SharedCacheGuardMiddleware"]
