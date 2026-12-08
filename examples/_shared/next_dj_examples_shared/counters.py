import threading
from collections.abc import Iterable

from django.core.cache import cache


class CacheCounters:
    """Counters in the default cache under one prefix, with the index of their keys.

    One lock serialises the index updates of a process, the reach of `LocMemCache`.
    """

    def __init__(self, prefix: str) -> None:
        """Name the prefix every counter key and the index key start with."""
        self.prefix = prefix
        self.index_key = f"{prefix}__index__"
        self._lock = threading.Lock()

    def key(self, name: str) -> str:
        """Return the cache key of the counter `name`."""
        return f"{self.prefix}{name}"

    def bump(self, name: str, by: int = 1, *, ttl: int | None = None) -> int:
        """Add `by` to the counter `name`, seeding it when missing, and index it.

        A `ttl` of `None` never expires, the right behaviour for a cumulative counter.
        """
        key = self.key(name)
        value = by if cache.add(key, by, timeout=ttl) else cache.incr(key, by)
        with self._lock:
            known = cache.get(self.index_key) or frozenset()
            if key not in known:
                cache.set(self.index_key, frozenset(known) | {key}, timeout=None)
        return int(value)

    def names(self) -> frozenset[str]:
        """Return the name of every counter the index holds."""
        known = cache.get(self.index_key) or frozenset()
        return frozenset(key.removeprefix(self.prefix) for key in known)

    def read(self, names: Iterable[str] | None = None) -> dict[str, int]:
        """Return `{name: value}` for `names`, or every indexed one, still cached."""
        wanted = self.names() if names is None else names
        found = cache.get_many([self.key(name) for name in wanted])
        return {key.removeprefix(self.prefix): int(v) for key, v in found.items()}

    def forget(self, names: Iterable[str]) -> None:
        """Drop `names` from the index, which is re-read under the lock.

        Writing back a copy read earlier would erase a counter bumped in between.
        """
        gone = {self.key(name) for name in names}
        with self._lock:
            known = cache.get(self.index_key) or frozenset()
            cache.set(self.index_key, frozenset(known) - gone, timeout=None)

    def drain(self) -> dict[str, int]:
        """Remove every indexed counter with the index and return what each held."""
        with self._lock:
            known = list(cache.get(self.index_key) or ())
            cache.delete(self.index_key)
        found = cache.get_many(known)
        cache.delete_many(known)
        return {key.removeprefix(self.prefix): int(v) for key, v in found.items()}
