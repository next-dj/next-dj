from __future__ import annotations

from itertools import cycle, repeat
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from next.caches import BoundedCache, LruCache


if TYPE_CHECKING:
    from collections.abc import Callable


_WARM = 512
_SMALL = 64
_CALLS = 1000

# Far past the bound, so every timed write is an eviction.
_OVERFLOW = 4096


def _keys(count: int, prefix: str = "section") -> list[Path]:
    """Path keys, because every memo built on these caches keys on a page path."""
    return [Path(f"/srv/site/pages/{prefix}_{index}/page.py") for index in range(count)]


def _filled[C: BoundedCache[Path, int]](cache: C, keys: list[Path]) -> C:
    for index, key in enumerate(keys):
        cache[key] = index
    return cache


def _batch(call: Callable[..., object], *args: object) -> Callable[[], None]:
    """Repeat a call too short to time alone, where a cold start is the whole cost."""

    def run() -> None:
        for _ in repeat(None, _CALLS):
            call(*args)

    return run


def _evicting_writes(cache: BoundedCache[Path, int]):
    """Return a callable writing one never-held key per round, keys prebuilt."""
    keys = cycle(_keys(_OVERFLOW, prefix="overflow"))

    def run() -> None:
        cache[next(keys)] = 0

    return run


class TestBenchBoundedCache:
    """`BoundedCache` backs the load-error and resolved-path memos."""

    @pytest.mark.benchmark(group="caches.bounded")
    def test_hits(self, benchmark) -> None:
        keys = _keys(_WARM)
        cache = _filled(BoundedCache[Path, int](), keys)
        benchmark(_batch(cache.get, keys[_WARM // 2]))

    @pytest.mark.benchmark(group="caches.bounded")
    def test_misses(self, benchmark) -> None:
        cache = _filled(BoundedCache[Path, int](), _keys(_WARM))
        absent = Path("/srv/site/pages/absent/page.py")
        benchmark(_batch(cache.get, absent))

    @pytest.mark.benchmark(group="caches.bounded")
    def test_writes_under_the_bound(self, benchmark) -> None:
        cache = _filled(BoundedCache[Path, int](), _keys(_WARM))
        key = Path("/srv/site/pages/rewritten/page.py")
        benchmark(_batch(cache.__setitem__, key, 1))

    @pytest.mark.benchmark(group="caches.bounded")
    def test_eviction(self, benchmark) -> None:
        cache = _filled(BoundedCache[Path, int](maxsize=_SMALL), _keys(_SMALL))
        benchmark(_evicting_writes(cache))


class TestBenchLruCache:
    """`LruCache` backs the plan cache, the page-root memo and the module memo."""

    @pytest.mark.benchmark(group="caches.lru")
    def test_hits(self, benchmark) -> None:
        keys = _keys(_WARM)
        cache = _filled(LruCache[Path, int](), keys)
        benchmark(_batch(cache.get, keys[_WARM // 2]))

    @pytest.mark.benchmark(group="caches.lru")
    def test_misses(self, benchmark) -> None:
        cache = _filled(LruCache[Path, int](), _keys(_WARM))
        absent = Path("/srv/site/pages/absent/page.py")
        benchmark(_batch(cache.get, absent))

    @pytest.mark.benchmark(group="caches.lru")
    def test_subscript_hits(self, benchmark) -> None:
        """The hot paths subscript rather than `get`, and the reorder is the cost."""
        keys = _keys(_WARM)
        cache = _filled(LruCache[Path, int](), keys)
        benchmark(_batch(cache.__getitem__, keys[_WARM // 2]))

    @pytest.mark.benchmark(group="caches.lru")
    def test_eviction(self, benchmark) -> None:
        cache = _filled(LruCache[Path, int](maxsize=_SMALL), _keys(_SMALL))
        benchmark(_evicting_writes(cache))
