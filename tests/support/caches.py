from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, Any

from django.core.cache import caches


if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    import pytest

    from next.caches import BoundedCache


def spied_store(monkeypatch: pytest.MonkeyPatch, prefix: str = "") -> list[str]:
    """Return the calls the default cache gets for keys of `prefix`, in order."""
    store, calls = caches["default"], []

    def counted(name: str, real: Callable[..., object]) -> Callable[..., object]:
        def call(key: str, *args: object, **kwargs: object) -> object:
            if key.startswith(prefix):
                calls.append(name)
            return real(key, *args, **kwargs)

        return call

    for name in ("add", "get", "set", "delete"):
        monkeypatch.setattr(store, name, counted(name, getattr(store, name)))
    return calls


def store_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """Have the default cache keep what JSON in UTF-8 keeps, as a store of text does."""
    store = caches["default"]
    put = store.set

    def through_json(key: str, value: object, timeout: int) -> None:
        put(key, json.loads(json.dumps(value, ensure_ascii=False).encode()), timeout)

    monkeypatch.setattr(store, "set", through_json)


def movable_clocks(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Return what sets the clocks of the cache and of its leases seconds from now."""
    started = {name: getattr(time, name)() for name in ("time", "monotonic")}

    def move(seconds: float, *names: str) -> None:
        for name in names or started:
            now = started[name] + seconds
            monkeypatch.setattr(time, name, lambda now=now: now)

    return move


def swallow_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """Have the default cache answer as a client that hides a server that is down."""
    store = caches["default"]
    for name, answer in (("add", False), ("get", None), ("set", None)):
        monkeypatch.setattr(store, name, lambda *_args, _answer=answer: _answer)


def assert_bounded_by_insert_age[S](
    install: Callable[[int], Sequence[BoundedCache[Any, Any]]],
    read: Callable[[S], object],
    subjects: Sequence[S],
    *,
    key_of: Callable[[S], Any] = lambda subject: subject,
) -> None:
    """Check that a memo evicts by insert age and a warm read reorders nothing."""
    first, second, third = subjects

    memos = install(1)
    read(first)
    read(second)
    for memo in memos:
        assert list(memo) == [key_of(second)]

    memos = install(2)
    read(first)
    read(second)
    read(first)
    read(third)
    for memo in memos:
        assert list(memo) == [key_of(second), key_of(third)]
