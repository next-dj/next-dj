"""The event loop waits of realtime, each ended by the framework clock."""

import asyncio
from collections.abc import AsyncGenerator, Iterable
from contextlib import asynccontextmanager, suppress

from next.ports import current_clock


@asynccontextmanager
async def within(seconds: float) -> AsyncGenerator[None]:
    """Cancel a block with `TimeoutError` once `seconds` pass on the clock."""
    loop, clock = asyncio.get_running_loop(), current_clock()
    async with asyncio.timeout(None) as timeout:
        timer = clock.call_at(loop, clock.now() + seconds, _expire, timeout)
        try:
            yield
        finally:
            timer.cancel()


def _expire(timeout: asyncio.Timeout) -> None:
    """End the block of `timeout` on the next step of its loop."""
    timeout.reschedule(asyncio.get_running_loop().time())


async def bounded(waiter: asyncio.Future[None], seconds: float) -> None:
    """Wait until `waiter` is done, resolving it once `seconds` pass on the clock."""
    clock = current_clock()
    timer = clock.call_at(
        asyncio.get_running_loop(), clock.now() + seconds, wake, waiter
    )
    try:
        await waiter
    finally:
        timer.cancel()


async def pause(seconds: float) -> None:
    """Sleep until `seconds` pass on the clock."""
    await bounded(asyncio.get_running_loop().create_future(), seconds)


async def unfinished[T](
    tasks: Iterable[asyncio.Future[T]], seconds: float
) -> set[asyncio.Future[T]]:
    """Wait for `tasks`, returning the ones that run on once `seconds` passed."""
    running = set(tasks)
    if running:
        with suppress(TimeoutError):
            async with within(seconds):
                await asyncio.wait(running)
    return {task for task in running if not task.done()}


def wake(waiter: asyncio.Future[None] | None) -> None:
    """Resolve `waiter` unless there is none or it is already done."""
    if waiter is not None and not waiter.done():
        waiter.set_result(None)


def retrieved[T](future: asyncio.Future[T]) -> None:
    """Mark a failure as seen, as every task that awaited `future` raised it itself."""
    if not future.cancelled():
        future.exception()


__all__ = ["bounded", "pause", "retrieved", "unfinished", "wake", "within"]
