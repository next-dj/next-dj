"""Ordered, versioned registry of the provider classes that register themselves."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, override

from next.caches import Registry
from next.introspect import class_address

from .signals import provider_registered


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from next.introspect import ClassAddress

    from .providers import RegisteredParameterProvider


_ADDRESS_ATTR: Final = "_provider_address"


def _address(cls: type) -> ClassAddress:
    """Return the address `cls` was declared at.

    The class keeps it, because only the load that declares a page class names its file.
    """
    held: ClassAddress | None = vars(cls).get(_ADDRESS_ATTR)
    if held is None:
        held = class_address(cls)
        setattr(cls, _ADDRESS_ATTR, held)
    return held


class ProviderRegistry(Registry):
    """Ordered list of provider classes with a version every resolver compares.

    A class registering under a held address replaces it, so a reload leaves one entry.
    """

    __slots__ = ("_index", "_ordered")

    def __init__(self) -> None:
        """Start empty at a fresh version."""
        super().__init__()
        self._ordered: list[type[RegisteredParameterProvider]] = []
        self._index: dict[ClassAddress, int] = {}

    def add(self, cls: type[RegisteredParameterProvider]) -> None:
        """Register `cls`, replacing an earlier class of the same address."""
        address = _address(cls)
        index = self._index.get(address)
        if index is None:
            self._index[address] = len(self._ordered)
            self._ordered.append(cls)
        else:
            self._ordered[index] = cls
        self.changed()
        provider_registered.send(sender=cls)

    def replace(self, classes: Iterable[type[RegisteredParameterProvider]]) -> None:
        """Put `classes` in place of the registered ones and move the version on."""
        self._ordered[:] = classes
        self._index = {_address(cls): i for i, cls in enumerate(self._ordered)}
        self.changed()

    @override
    def clear(self) -> None:
        """Drop every registered class."""
        self._ordered.clear()
        self._index.clear()

    def __iter__(self) -> Iterator[type[RegisteredParameterProvider]]:
        """Iterate over the classes in registration order."""
        return iter(self._ordered)

    def __len__(self) -> int:
        """Return how many classes have registered."""
        return len(self._ordered)


provider_registry: ProviderRegistry = ProviderRegistry()

__all__ = ["ProviderRegistry", "provider_registry"]
