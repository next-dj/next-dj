from collections.abc import AsyncIterator
from contextlib import aclosing

import pytest

from next.streams import OwnedStreamingResponse


class TestOwnedStreamingResponse:
    """A reader that stops early closes the async body behind the response."""

    async def test_a_reader_that_stops_closes_the_body_in_its_task(self) -> None:
        closed: list[bool] = []

        async def body() -> AsyncIterator[bytes]:
            try:
                yield b"first"
                yield b"second"
            finally:
                closed.append(True)

        response = OwnedStreamingResponse(body())
        async with aclosing(aiter(response)) as parts:
            first = await anext(parts)
        assert first == b"first"
        assert closed == [True]

    async def test_a_sync_body_streams_unowned(self) -> None:
        response = OwnedStreamingResponse([b"only"])
        with pytest.warns(Warning, match="must consume synchronous iterators"):
            parts = [part async for part in response]
        assert (response.body, parts) == (None, [b"only"])
