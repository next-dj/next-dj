"""In-process memos of the framework and the sources whose moves drop them.

A memo attaches to the sources it names, so a reset is one move, not one receiver each.
"""

from __future__ import annotations

import contextlib
import functools
import itertools
import logging
import os
import threading
import weakref
from abc import ABC, abstractmethod
from collections import OrderedDict
from dataclasses import dataclass
from enum import Enum
from types import MethodType
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Final,
    Literal,
    Protocol,
    cast,
    overload,
    override,
)
from weakref import WeakSet


if TYPE_CHECKING:
    from collections.abc import Callable, Hashable, Iterator


logger = logging.getLogger(__name__)

type Sources = tuple[Source, ...]

# Far above a project's page count, so it only limits memory against endless keys.
DEFAULT_CACHE_SIZE = 2048

PAGE_HEADROOM: Final = 2
"""The entries a `PageCache` holds per routed page, covering its ancestor entries."""


class _Pinned:
    """A reset held strongly, read through the same call as a weak one."""

    __slots__ = ("_reset",)

    def __init__(self, reset: Callable[[], object]) -> None:
        """Hold `reset` for the life of the process."""
        self._reset = reset

    def __call__(self) -> Callable[[], object]:
        """Return the held reset."""
        return self._reset


class _Mutex(Protocol):
    """What a lock of `threading` answers, plain or re-entrant."""

    def acquire(self, *, blocking: bool = True, timeout: float = -1) -> bool:
        """Take the lock."""

    def release(self) -> None:
        """Let the lock go."""


class _Renewable(ABC):
    """A lock that a forked child holds free, as no thread of its parent can let it go.

    Every lock that outlives a request is one, so a fork renews them all in one pass.
    """

    __slots__ = ("__weakref__", "_lock")

    def __init__(self) -> None:
        """Start free and enrol for renewal in a forked child."""
        self._lock = self._make()
        _LOCKS.enrol(self)

    @abstractmethod
    def _make(self) -> _Mutex:
        """Return a free lock of the kind this one wraps."""

    def __enter__(self) -> bool:
        """Wait for the lock and hold it for the block."""
        return self._lock.acquire()

    def __exit__(self, *exc_info: object) -> None:
        """Let the lock go."""
        self._lock.release()

    def acquire(self, *, blocking: bool = True, timeout: float = -1) -> bool:
        """Take the lock, waiting at most `timeout` seconds while `blocking`."""
        return self._lock.acquire(blocking=blocking, timeout=timeout)

    def release(self) -> None:
        """Let the lock go."""
        self._lock.release()

    def renew(self) -> None:
        """Take a free lock in place of one a thread of the parent may hold."""
        self._lock = self._make()


class ForkLock(_Renewable):
    """A plain lock that a forked child holds free."""

    __slots__ = ()

    @override
    def _make(self) -> threading.Lock:
        return threading.Lock()

    def locked(self) -> bool:
        """Whether a thread holds the lock."""
        return cast("threading.Lock", self._lock).locked()


class ForkRLock(_Renewable):
    """A re-entrant lock that a forked child holds free."""

    __slots__ = ()

    @override
    def _make(self) -> _Mutex:
        return threading.RLock()


class _Locks:
    """Every live lock a forked child keeps using, renewed together in the child."""

    __slots__ = ("_held",)

    def __init__(self) -> None:
        """Start with no lock enrolled."""
        self._held: WeakSet[_Renewable] = WeakSet()

    def enrol(self, lock: _Renewable) -> None:
        """Renew `lock` in every forked child for as long as it lives."""
        self._held.add(lock)

    def renew(self) -> None:
        """Give every enrolled lock a free one."""
        for lock in tuple(self._held):
            lock.renew()


_LOCKS: Final = _Locks()


def lock() -> ForkLock:
    """Return a new lock that a forked child holds free."""
    return ForkLock()


def rlock() -> ForkRLock:
    """Return a new re-entrant lock that a forked child holds free."""
    return ForkRLock()


def brief_lock() -> threading.Lock:
    """Return a new lock for an owner that ends with one request, stream or call.

    No forked child takes such an owner over, so a fork neither lists nor renews it.
    """
    return threading.Lock()


def brief_rlock() -> threading.RLock:
    """Return a new re-entrant lock for an owner that ends with one request."""
    return threading.RLock()


# Serialises `PageCache.fit`, so every page cache ends with the bound of the same call.
_FIT_LOCK: Final = lock()


class Source:
    """A named origin of process state, whose move runs every reset attached to it.

    A memo that compares on read, like a page plan, reads `version` instead.
    """

    __slots__ = ("_lock", "_resets", "name", "version")

    def __init__(self, name: str) -> None:
        """Start at version zero with no reset attached."""
        self.name = name
        self.version = 0
        self._lock = lock()
        self._resets: list[Callable[[], Callable[[], object] | None]] = []
        _SOURCES.append(self)

    def attach(self, reset: Callable[[], object]) -> None:
        """Run `reset` on every move, held weakly when its object can be referenced so.

        A memo owned by an instance then leaves the source together with its owner.
        """
        held: Callable[[], Callable[[], object] | None] = _Pinned(reset)
        if isinstance(reset, MethodType):
            # A slotted object without `__weakref__` keeps its reset pinned instead.
            with contextlib.suppress(TypeError):
                held = weakref.WeakMethod(reset)
        with self._lock:
            self._resets.append(held)

    def move(self) -> None:
        """Run every live reset in the order it attached, then advance the version.

        A reader stamping the version mid-move keeps the old one, so it builds again.
        """
        with self._lock:
            resets = [reset for ref in self._resets if (reset := ref()) is not None]
            if len(resets) < len(self._resets):
                self._resets = [ref for ref in self._resets if ref() is not None]
        failures = [
            failure for reset in resets if (failure := self._run(reset)) is not None
        ]
        with self._lock:
            self.version += 1
        if failures:
            msg = f"resets of the {self.name} source failed"
            raise ExceptionGroup(msg, failures)

    def _run(self, reset: Callable[[], object]) -> Exception | None:
        """Run `reset` and return what it raised, logged, so it stops no other reset."""
        try:
            reset()
        except Exception as error:
            logger.exception("a reset of the %s source failed", self.name)
            return error
        return None


_SOURCES: list[Source] = []


def sources() -> tuple[Source, ...]:
    """Return every source of the process, in the order each was made."""
    return tuple(_SOURCES)


SETTINGS: Final = Source("settings")
"""Moves on any Django setting change and on every framework settings reload."""

FRAMEWORK: Final = Source("framework")
"""Moves on a framework settings reload only, for state too costly to drop on any."""

ROUTES: Final = Source("routes")
"""Moves when the routes reload, so whatever was read off the page trees goes."""

FORK: Final = Source("fork")
"""Moves in a forked child, which holds none of its parent's threads and streams."""


class Serials:
    """Draws serial numbers process-wide, so no two holders of one share it."""

    __slots__ = ("_draws", "_lock")

    def __init__(self) -> None:
        """Start at one, as zero stands for a version nothing has moved yet."""
        self._draws = itertools.count(1)
        self._lock = lock()

    def draw(self) -> int:
        """Return the next serial number."""
        with self._lock:
            return next(self._draws)


SERIALS: Final = Serials()
"""The process-wide draw every version and unique token in the framework takes from."""


class Registry(ABC):
    """A registry whose every change draws a new `version` from `SERIALS`.

    A draw replaces the counter, so no concurrent change is lost or shares a version.
    """

    def __init__(self, *, depends: Sources = ()) -> None:
        """Start at a fresh version and reset when a source in `depends` moves."""
        self.version = SERIALS.draw()
        for source in depends:
            source.attach(self.reset)

    def changed(self) -> int:
        """Draw the version of a change just made, which a memo compares on read."""
        version = self.version = SERIALS.draw()
        return version

    @abstractmethod
    def clear(self) -> None:
        """Put back what the registry held when it was made."""

    def reset(self) -> None:
        """Put back what the registry held when it was made, as a change."""
        self.clear()
        self.changed()


def _forked() -> None:
    """Free every lock of the framework, then move `FORK` in the child."""
    _LOCKS.renew()
    FORK.move()


def _watch_forks() -> None:
    """Move `FORK` in every forked child, nothing on a platform that cannot fork."""
    register = getattr(os, "register_at_fork", None)
    if register is not None:
        register(after_in_child=_forked)


_watch_forks()


class _Holders:
    """The lock of one key and how many threads hold or wait on it."""

    __slots__ = ("count", "lock")

    def __init__(self) -> None:
        """Start with a free re-entrant lock and no holder."""
        self.lock = threading.RLock()
        self.count = 0


class KeyedLocks[K]:
    """One re-entrant lock per key, kept exactly while a thread holds or waits on it.

    Counting holders under a short guard drops a lock only when nobody can hold it.
    """

    __slots__ = ("__weakref__", "_guard", "_held")

    def __init__(self) -> None:
        """Start with no key held and drop every key in a forked child."""
        self._guard = lock()
        self._held: dict[K, _Holders] = {}
        FORK.attach(self.forked)

    def __len__(self) -> int:
        """Return how many keys a thread holds or waits on."""
        return len(self._held)

    @contextlib.contextmanager
    def hold(self, key: K) -> Iterator[None]:
        """Hold the lock of `key` for the block, waiting while another thread has it."""
        with self._guard:
            holders = self._held.get(key)
            if holders is None:
                holders = self._held[key] = _Holders()
            holders.count += 1
        try:
            with holders.lock:
                yield
        finally:
            with self._guard:
                holders.count -= 1
                # A fork may have swapped the table while the forking thread held `key`.
                if not holders.count and self._held.get(key) is holders:
                    del self._held[key]

    def forked(self) -> None:
        """Drop every key, as a forked child has none of the threads that held them."""
        self._held = {}


class _Epoch:
    """The moves one memo has seen, which a build reads to tell it was overtaken."""

    __slots__ = ("value",)

    def __init__(self) -> None:
        """Start at no move."""
        self.value = 0


class Memoised[R](Protocol):
    """A memoised function, called as the one it wraps and cleared on demand."""

    def __call__(self, *args: Hashable, **kwargs: Hashable) -> R:
        """Return the held result for the arguments, built on the first call."""

    def cache_clear(self) -> None:
        """Drop every held result."""


def memo[R](
    *depends: Source, maxsize: int | None = None
) -> Callable[[Callable[..., R]], Memoised[R]]:
    """Memoise a function until any source in `depends` moves.

    A hit stays one call of the `functools` cache, and an overtaken build runs again.
    """

    def decorate(function: Callable[..., R]) -> Memoised[R]:
        epoch = _Epoch()

        @functools.wraps(function)
        def build(*args: object, **kwargs: object) -> R:
            seen = epoch.value
            value = function(*args, **kwargs)
            # A move counts before it clears, and the cache stores right after this
            # check, its own lock holding a clear off on a build without the GIL.
            if epoch.value != seen:
                return cached(*args, **kwargs)
            return value

        cached = functools.lru_cache(maxsize=maxsize)(build)

        def reset() -> None:
            epoch.value += 1
            cached.cache_clear()

        for source in depends:
            source.attach(reset)
        return cached

    return decorate


def pure_cache[R](
    maxsize: int | None = None,
) -> Callable[[Callable[..., R]], Memoised[R]]:
    """Memoise a function whose result follows only from its arguments and the code."""
    return functools.lru_cache(maxsize=maxsize)


class BoundedCache[K, V]:
    """A cache that evicts oldest-inserted entries first, cheaper to read than LRU."""

    __slots__ = ("__weakref__", "_entries", "_maxsize")

    def __init__(
        self, maxsize: int = DEFAULT_CACHE_SIZE, *, depends: Sources = ()
    ) -> None:
        """Hold at most `maxsize` entries, cleared when a source in `depends` moves."""
        self._maxsize = maxsize
        self._entries: OrderedDict[K, V] = OrderedDict()
        for source in depends:
            source.attach(self.clear)

    def __getitem__(self, key: K) -> V:
        """Return the entry under `key`, raising `KeyError` when there is none."""
        return self._entries[key]

    def __setitem__(self, key: K, value: V) -> None:
        """Store `value` under `key` and evict the oldest entry once past the bound."""
        self._entries[key] = value
        if len(self._entries) > self._maxsize:
            try:
                self._entries.popitem(last=False)
            except KeyError:
                # A concurrent clear may have emptied the cache, so it is in bound.
                return

    def __contains__(self, key: object) -> bool:
        """Return whether `key` currently holds an entry."""
        return key in self._entries

    def __iter__(self) -> Iterator[K]:
        """Iterate the held keys, from the oldest to the newest."""
        return iter(self._entries)

    def __len__(self) -> int:
        """Return how many entries are held."""
        return len(self._entries)

    @overload
    def get(self, key: K) -> V | None: ...

    @overload
    def get[D](self, key: K, default: D) -> V | D: ...

    def get(self, key: K, default: object = None) -> object:
        """Return the entry under `key`, or `default` when there is none."""
        return self._entries.get(key, default)

    def pop(self, key: K) -> None:
        """Drop the entry under `key`, tolerating a key that holds none."""
        self._entries.pop(key, None)

    def clear(self) -> None:
        """Drop every entry."""
        self._entries.clear()


class PageCache[K, V](BoundedCache[K, V]):
    """A FIFO cache keyed by page, whose bound follows the routed page count."""

    __slots__ = ()

    _bound: ClassVar[int] = DEFAULT_CACHE_SIZE
    _instances: ClassVar[WeakSet[PageCache[Any, Any]]] = WeakSet()

    def __init__(self, *, depends: Sources = ()) -> None:
        """Start at the bound that the last URL build set."""
        super().__init__(PageCache._bound, depends=depends)
        PageCache._instances.add(self)

    @staticmethod
    def fit(page_count: int) -> None:
        """Set every page cache bound to `PAGE_HEADROOM` entries per routed page.

        The bound never falls below `DEFAULT_CACHE_SIZE`.
        """
        bound = max(DEFAULT_CACHE_SIZE, page_count * PAGE_HEADROOM)
        with _FIT_LOCK:
            if bound == PageCache._bound:
                return
            PageCache._bound = bound
            for cache in list(PageCache._instances):
                cache.rebound(bound)

    def rebound(self, bound: int) -> None:
        """Hold at most `bound` entries from now on, dropping the oldest past it."""
        self._maxsize = bound
        entries = self._entries
        while len(entries) > self._maxsize:
            try:
                entries.popitem(last=False)
            except KeyError:
                return


class LruCache[K, V](BoundedCache[K, V]):
    """A bounded cache that evicts the least recently read entry first."""

    __slots__ = ()

    @override
    def __getitem__(self, key: K) -> V:
        """Return the entry under `key` and mark it as the most recently read."""
        # Lookup first, so an unhashable key raises `TypeError` to bypass the cache.
        value = self._entries[key]
        self._entries.move_to_end(key)
        return value

    @override
    def __setitem__(self, key: K, value: V) -> None:
        """Store `value` as the newest entry and evict the oldest past the bound."""
        self._entries[key] = value
        try:
            self._entries.move_to_end(key)
            if len(self._entries) > self._maxsize:
                self._entries.popitem(last=False)
        except KeyError:
            # A concurrent eviction removed this key and already restored the bound.
            return

    @overload
    def get(self, key: K) -> V | None: ...

    @overload
    def get[D](self, key: K, default: D) -> V | D: ...

    @override
    def get(self, key: K, default: object = None) -> object:
        """Return the entry under `key` and refresh it, or `default` for a miss.

        A concurrent eviction between the lookup and the refresh counts as a miss.
        """
        entries = self._entries
        try:
            value = entries[key]
            entries.move_to_end(key)
        except KeyError:
            return default
        return value


class WeakCache[K, V]:
    """A cache whose entries live exactly as long as the objects they are keyed by."""

    __slots__ = ("__weakref__", "_entries")

    def __init__(self, *, depends: Sources) -> None:
        """Start empty, cleared when a source in `depends` moves."""
        self._entries: weakref.WeakKeyDictionary[K, V] = weakref.WeakKeyDictionary()
        for source in depends:
            source.attach(self.clear)

    def __getitem__(self, key: K) -> V:
        """Return the entry under `key`, raising `KeyError` when there is none."""
        return self._entries[key]

    def __setitem__(self, key: K, value: V) -> None:
        """Store `value` under `key` for as long as `key` lives."""
        self._entries[key] = value

    def __contains__(self, key: object) -> bool:
        """Return whether `key` currently holds an entry."""
        return key in self._entries

    def __len__(self) -> int:
        """Return how many entries are held."""
        return len(self._entries)

    def get(self, key: K) -> V | None:
        """Return the entry under `key`, or `None` when there is none."""
        return self._entries.get(key)

    def clear(self) -> None:
        """Drop every entry."""
        self._entries.clear()


class IdentityMemo[V]:
    """Hold one value, kept while the key it was built for is the same object.

    The key and the value share one tuple, so a racing read never pairs them wrong.
    """

    __slots__ = ("_held",)

    def __init__(self) -> None:
        """Start empty."""
        self._held: tuple[object, V] | None = None

    def get(self, key: object, build: Callable[[], V]) -> V:
        """Return the value held for `key`, building and keeping it on a miss."""
        held = self._held
        if held is not None and held[0] is key:
            return held[1]
        value = build()
        self._held = (key, value)
        return value

    def forget(self) -> None:
        """Drop the held value, so the next read builds again."""
        self._held = None


_EMPTY: Final = object()


class Memo[V]:
    """Hold one value built on first read, dropped when a source it depends on moves.

    A build that a move overtakes keeps nothing, so it never outlives the move.
    """

    __slots__ = ("__weakref__", "_epoch", "_value")

    def __init__(self, *, depends: Sources) -> None:
        """Start empty and attach to every source in `depends`."""
        self._value: object = _EMPTY
        self._epoch = 0
        for source in depends:
            source.attach(self.forget)

    def get(self, build: Callable[[], V]) -> V:
        """Return the held value, building and keeping it on the first read."""
        value = self._value
        if value is _EMPTY:
            epoch = self._epoch
            value = build()
            if epoch == self._epoch:
                self._value = value
        return cast("V", value)

    def forget(self) -> None:
        """Drop the held value, so the next read builds again."""
        self._epoch += 1
        self._value = _EMPTY


@dataclass(frozen=True, slots=True)
class Unkept[V]:
    """A value a build answers its caller with and asks the memo not to keep."""

    value: V


class KeyedMemo[K, V]:
    """Hold one value, kept while a read asks for it with the key it was built for.

    The key and the value share one tuple, so a racing read never pairs them wrong.
    """

    __slots__ = ("__weakref__", "_epoch", "_held")

    def __init__(self, *, depends: Sources) -> None:
        """Start empty and attach to every source in `depends`."""
        self._held: tuple[K, V] | None = None
        self._epoch = 0
        for source in depends:
            source.attach(self.forget)

    def get(self, key: K, build: Callable[[K], V | Unkept[V]]) -> V:
        """Return the value held for an equal `key`, building it from `key` on a miss.

        A build answering `Unkept`, or one a move overtakes, serves the read alone.
        """
        held = self._held
        if held is not None and (held[0] is key or held[0] == key):
            return held[1]
        epoch = self._epoch
        built = build(key)
        if isinstance(built, Unkept):
            return built.value
        if epoch == self._epoch:
            self._held = (key, built)
        return built

    def forget(self) -> None:
        """Drop the held value, so the next read builds again."""
        self._epoch += 1
        self._held = None


class _Empty(Enum):
    """Type of the empty marker of `Lazy`, so a held value narrows without a cast."""

    EMPTY = "empty"


_UNBUILT: Final = _Empty.EMPTY


class Lazy[V]:
    """Hold the value `build` makes on first read, or the one put in its place.

    A build that a move or a put overtakes keeps nothing, so it never outlives either.
    """

    __slots__ = ("__weakref__", "_build", "_epoch", "_value")

    def __init__(self, build: Callable[[], V], *, depends: Sources) -> None:
        """Start unbuilt and attach to every source in `depends`."""
        self._build = build
        self._value: V | Literal[_Empty.EMPTY] = _UNBUILT
        self._epoch = 0
        for source in depends:
            source.attach(self.forget)

    def get(self) -> V:
        """Return the held value, building and keeping it on the first read."""
        value = self._value
        if value is _UNBUILT:
            epoch = self._epoch
            value = self._build()
            if epoch == self._epoch:
                self._value = value
        return value

    def peek(self) -> V | None:
        """Return the held value, `None` while nothing is built or put."""
        value = self._value
        return None if value is _UNBUILT else value

    def put(self, value: V) -> None:
        """Hold `value` in place of whatever was built or put before."""
        self._epoch += 1
        self._value = value

    def forget(self) -> None:
        """Drop the held value, so the next read builds again."""
        self._epoch += 1
        self._value = _UNBUILT


class PerThread[V]:
    """Hold one value per thread, built by `build` on the first read on that thread.

    A move replaces the thread-local storage whole, so every thread builds afresh.
    """

    __slots__ = ("__weakref__", "_build", "_local")

    def __init__(self, build: Callable[[], V], *, depends: Sources) -> None:
        """Start with no value on any thread and attach to every source in `depends`."""
        self._build = build
        self._local = threading.local()
        for source in depends:
            source.attach(self.forget)

    def get(self) -> V:
        """Return the value of the calling thread, building it on the first read."""
        local = self._local
        try:
            value: V = local.value
        except AttributeError:
            value = self._build()
            local.value = value
        return value

    def forget(self) -> None:
        """Drop the value of every thread, so each next read builds again."""
        self._local = threading.local()


__all__ = [
    "DEFAULT_CACHE_SIZE",
    "FORK",
    "FRAMEWORK",
    "PAGE_HEADROOM",
    "ROUTES",
    "SERIALS",
    "SETTINGS",
    "BoundedCache",
    "ForkLock",
    "ForkRLock",
    "IdentityMemo",
    "KeyedLocks",
    "KeyedMemo",
    "Lazy",
    "LruCache",
    "Memo",
    "Memoised",
    "PageCache",
    "PerThread",
    "Registry",
    "Serials",
    "Source",
    "Sources",
    "Unkept",
    "WeakCache",
    "brief_lock",
    "brief_rlock",
    "lock",
    "memo",
    "pure_cache",
    "rlock",
    "sources",
]
