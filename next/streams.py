"""A streaming response whose reader's close reaches the async body it was built on."""

from collections.abc import AsyncGenerator, AsyncIterable, AsyncIterator, Iterable
from contextlib import aclosing, nullcontext
from typing import override

from django.http import StreamingHttpResponse


class OwnedStreamingResponse(StreamingHttpResponse):
    """A streaming response that closes its async body as its reader closes it.

    Django closes only the iterator it reads, so the body would wait for its collection.
    """

    def __init__(
        self,
        streaming_content: Iterable[object] | AsyncIterable[object] = (),
        *args: object,
        **kwargs: object,
    ) -> None:
        """Hold the async body it is built on, which middleware may wrap afterwards."""
        super().__init__(streaming_content, *args, **kwargs)
        self.body: AsyncGenerator[object, None] | None = (
            streaming_content if isinstance(streaming_content, AsyncGenerator) else None
        )

    @override
    async def __aiter__(self) -> AsyncIterator[bytes]:
        """Yield the stream, closing the body in the reader's task once it stops."""
        body = self.body
        async with nullcontext() if body is None else aclosing(body):
            async for part in super().__aiter__():
                yield part


__all__ = ["OwnedStreamingResponse"]
