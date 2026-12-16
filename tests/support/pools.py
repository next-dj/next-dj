import threading
from collections.abc import Callable
from concurrent.futures import Executor
from dataclasses import dataclass

import pytest

from next.bridge.workers import WorkerPool
from tests.support.waits import WAIT


@dataclass(frozen=True, slots=True)
class PoolCall:
    """One call a `WorkerPool` handed to its threads."""

    func: Callable[..., object]
    args: tuple[object, ...]
    kwargs: dict[str, object]


def _spied(monkeypatch: pytest.MonkeyPatch, method: str) -> list[PoolCall]:
    """Record every call the async `method` of any `WorkerPool` runs, all the same."""
    calls: list[PoolCall] = []
    original = getattr(WorkerPool, method)

    async def spy(
        pool: WorkerPool,
        func: Callable[..., object],
        /,
        *args: object,
        **kwargs: object,
    ) -> object:
        calls.append(PoolCall(func, args, kwargs))
        return await original(pool, func, *args, **kwargs)

    monkeypatch.setattr(WorkerPool, method, spy)
    return calls


def spied_offloads(monkeypatch: pytest.MonkeyPatch) -> list[PoolCall]:
    """Record every call any `WorkerPool.offload` runs."""
    return _spied(monkeypatch, "offload")


def spied_runs(monkeypatch: pytest.MonkeyPatch) -> list[PoolCall]:
    """Record every call any `WorkerPool.run` runs."""
    return _spied(monkeypatch, "run")


def blocked(executor: Executor, gate: threading.Event) -> None:
    """Hold one thread of `executor` until `gate` opens."""
    started = threading.Event()

    def block() -> bool:
        started.set()
        return gate.wait(WAIT)

    executor.submit(block)
    assert started.wait(WAIT)
