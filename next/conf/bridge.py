"""The shape of the `BRIDGE` scope, which bounds each blocking wait of the framework."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from next.caches import IdentityMemo
from next.conf.durations import parse_duration
from next.errors import DurationError

from .merge import FROZEN_DEFAULTS
from .settings import next_framework_settings
from .shapes import Section, Shape, enforce


SCOPE: Final = "BRIDGE"


def _deadline(value: object) -> bool:
    if value is None:
        return True
    try:
        return parse_duration(value) > 0
    except DurationError:
        return False


SHAPE: Final = Section(
    {"DEADLINE": Shape(_deadline, "a duration above 0, in seconds or as '2s', or None")}
)
"""Every `BRIDGE` key with what it accepts."""


@dataclass(frozen=True, slots=True)
class BridgeSettings:
    """The `BRIDGE` scope read once, each omitted key at its default."""

    deadline: float | None


def read_settings(scope: Mapping[str, object]) -> BridgeSettings:
    """Return the settings `scope` asks for, refusing a value outside its shape."""
    defaults: Mapping[str, Any] = FROZEN_DEFAULTS[SCOPE]
    enforce(f"NEXT_FRAMEWORK[{SCOPE!r}]", scope, SHAPE)
    deadline = scope.get("DEADLINE", defaults["DEADLINE"])
    return BridgeSettings(None if deadline is None else parse_duration(deadline))


def _read() -> BridgeSettings:
    """Read the settings of the merged `BRIDGE` mapping."""
    return read_settings(next_framework_settings.BRIDGE)


_SETTINGS: Final[IdentityMemo[BridgeSettings]] = IdentityMemo()


def bridge_settings() -> BridgeSettings:
    """Return the `BRIDGE` settings, read again once the merged mapping moves."""
    return _SETTINGS.get(next_framework_settings.BRIDGE, _read)


__all__ = ["SCOPE", "SHAPE", "BridgeSettings", "bridge_settings", "read_settings"]
