"""The request-lane hops whose response ended while a job of theirs still ran.

A hung sync job cannot be stopped, so its response leaves it here instead of waiting.
"""

import asyncio
from typing import Final

from next.caches import FORK, lock


class Orphans:
    """Hold each hop its response left until its job returns, counted as hung meanwhile.

    The hop gives back its request permit and closes its connections as it returns.
    """

    __slots__ = ("_hops", "_lock")

    def __init__(self) -> None:
        """Hold no hop."""
        self._lock = lock()
        self._hops: set[asyncio.Task[None]] = set()

    @property
    def hung(self) -> int:
        """Return how many hops still run a job their response no longer waits for."""
        return len(self._hops)

    def adopt(self, hop: asyncio.Task[None]) -> int:
        """Keep `hop` alive until it ends and return the hops now hung."""
        with self._lock:
            self._hops.add(hop)
            held = len(self._hops)
        hop.add_done_callback(self._ended)
        return held

    def _ended(self, hop: asyncio.Task[None]) -> None:
        with self._lock:
            self._hops.discard(hop)

    def forget(self) -> None:
        """Drop every hop, as a forked child runs none of its parent's."""
        self._hops = set()


orphans: Final = Orphans()
"""The hung request-lane hops of this process."""

FORK.attach(orphans.forget)


__all__ = ["Orphans", "orphans"]
