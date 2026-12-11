"""Reads of the nested `NEXT_FRAMEWORK` scopes, with missing keys taken from `DEFAULTS`.

The merge replaces a default scope whole, so a key the user leaves out is read here.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TypeGuard

from .merge import FROZEN_DEFAULTS
from .settings import next_framework_settings
from .shapes import require


def scope_value(name: str, key: str) -> object:
    """Return `key` of the `name` scope, or its default when the user omits it."""
    held = getattr(next_framework_settings, name)
    if isinstance(held, Mapping) and key in held:
        return held[key]
    return FROZEN_DEFAULTS[name].get(key)


def scope_setting[T](
    name: str, key: str, usable: Callable[[object], TypeGuard[T]], expected: str
) -> T:
    """Return `key` of the `name` scope as `usable` types it, refusing any misfit.

    The system check of the key asks `usable` too, so both name the same values.
    """
    value = scope_value(name, key)
    if usable(value):
        return value
    return require(f"NEXT_FRAMEWORK[{name!r}][{key!r}]", value, usable, expected)


__all__ = ["scope_setting", "scope_value"]
