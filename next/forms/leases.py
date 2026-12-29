"""The keys of a cache one request takes for a time, so no other one does its work."""

import secrets
import time
from typing import Final

from django.core.cache import caches

from .errors import FormStoreError


_TAKE_PAUSES: Final = (0.0, 0.05, 0.1)
"""The seconds ahead of each time a key is asked for, the first one at once."""


def lease_value() -> str:
    """Return a value no other lease holds, with the moment it was made in front."""
    return f"{time.time():.3f}/{time.monotonic():.3f}/{secrets.token_hex(16)}"


def leased(value: str, seconds: float) -> bool:
    """Whether a lease of `seconds` under `value` still runs, so nobody took its key.

    Both clocks have to say so, as one may be set back and the other stops in a sleep.
    """
    wall, steady, _token = value.split("/")
    past = max(time.time() - float(wall), time.monotonic() - float(steady))
    return past < seconds


def take_key(alias: str, key: str, value: object, seconds: int) -> object:
    """Put `value` under a free `key` of the cache `alias` and return what it holds.

    A holder may free it between the two steps, and a replica may not have it yet, so a
    key that reads as free is asked for again after a pause. One that is neither free
    nor held to the end is a failure the client of the cache hides.
    """
    store = caches[alias]
    for pause in _TAKE_PAUSES:
        if pause:
            time.sleep(pause)
        if store.add(key, value, seconds):
            return value
        held = store.get(key)
        if held is not None:
            return held
    raise FormStoreError(alias)


def free_key(alias: str, key: str, value: str, seconds: int) -> None:
    """Free the `key` leased under `value`, reading it first only past the lease."""
    store = caches[alias]
    if leased(value, seconds) or store.get(key) == value:
        store.delete(key)


__all__ = ["free_key", "lease_value", "leased", "take_key"]
