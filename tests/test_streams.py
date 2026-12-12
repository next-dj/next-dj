import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing

import pytest

from next.streams import OwnedStreamingResponse


class TestOwnedStreamingResponse:
    """A reader that stops early closes the async body behind the response."""

    def test_a_reader_that_stops_closes_the_body_in_its_task(self) -> None:
        closed: list[bool] = []

        async def body() -> AsyncIterator[bytes]:
            try:
                yield b"first"
                yield b"second"
            finally:
                closed.append(True)

        async def read() -> tuple[bytes, list[bool]]:
            response = OwnedStreamingResponse(body())
            async with aclosing(aiter(response)) as parts:
                first = await anext(parts)
            return first, list(closed)

        assert asyncio.run(read()) == (b"first", [True])

    def test_a_sync_body_streams_unowned(self) -> None:
        response = OwnedStreamingResponse([b"only"])

        async def read() -> list[bytes]:
            return [part async for part in response]

        with pytest.warns(Warning, match="must consume synchronous iterators"):
            parts = asyncio.run(read())
        assert (response.body, parts) == (None, [b"only"])
