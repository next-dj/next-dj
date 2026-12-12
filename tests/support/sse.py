import asyncio
from collections.abc import Callable, MutableMapping

from django.core.handlers.asgi import ASGIHandler
from django.http import StreamingHttpResponse
from django.http.response import HttpResponseBase

from next.testing import SignalEvent


def of_response(
    response: HttpResponseBase, request: object = None
) -> Callable[[SignalEvent], bool]:
    """Return a `where` filter keeping the events of `response` and of its `request`.

    `request_finished` names only a handler class, so each response gets its own.
    """
    handler = type("OwnedHandler", (ASGIHandler,), {})
    response._handler_class = handler

    def where(event: SignalEvent) -> bool:
        return event.sender is handler or (
            request is not None and event.kwargs.get("request") is request
        )

    return where


class StalledSend:
    """ASGI `send` that delivers `delivered` body chunks, then blocks for good.

    It stands for a client with a zero TCP window, whose server never drains a write.
    """

    def __init__(self, delivered: int) -> None:
        """Let `delivered` body chunks through before every later send blocks."""
        self.delivered = delivered
        self.bodies: list[bytes] = []
        self.blocked = asyncio.Event()
        self._wrote = asyncio.Event()

    async def __call__(self, message: MutableMapping[str, object]) -> None:
        """Record a body chunk, or block forever once the quota is spent."""
        if message["type"] != "http.response.body":
            return
        if len(self.bodies) >= self.delivered:
            self.blocked.set()
            await asyncio.Event().wait()
        body = message.get("body", b"")
        assert isinstance(body, bytes)
        self.bodies.append(body)
        self._wrote.set()

    async def received(self, count: int) -> None:
        """Wait until at least `count` body chunks have been delivered."""
        while len(self.bodies) < count:
            self._wrote.clear()
            await self._wrote.wait()


async def serve_stream(
    response: StreamingHttpResponse,
    send: StalledSend | None = None,
    *,
    within: float = 5.0,
) -> asyncio.Task[None]:
    """Write `response` through Django's ASGI sender and return its finished task.

    The task runs alone, so a cancelled sender leaves the calling test running.
    """
    task = asyncio.create_task(
        ASGIHandler().send_response(response, send or StalledSend(delivered=10**6))
    )
    async with asyncio.timeout(within):
        await asyncio.wait({task})
    return task
