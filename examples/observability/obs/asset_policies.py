from collections.abc import Hashable

from next.assets import CollectedAsset, UrlDedup

from .metrics import incr


class InstrumentedDedup(UrlDedup):
    """`UrlDedup` that counts dedup-key generations per asset kind."""

    def __init__(self) -> None:
        """Track which keys were already seen during this collector lifetime."""
        self._seen: set[Hashable] = set()

    def key(self, asset: CollectedAsset) -> Hashable:
        """Return the parent key and bump the per-kind counter on a hit."""
        result = super().key(asset)
        if result in self._seen:
            incr("assets.dedup", str(asset.kind))
        else:
            self._seen.add(result)
        incr("assets.kind", str(asset.kind))
        return result
