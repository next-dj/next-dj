"""The durations a setting or an option takes, in seconds or as a `"2s"` literal."""

import re
import reprlib
from typing import Final

from next.errors import DurationError


MAX_DURATION: Final = 86_400
"""The longest duration an option takes, one day in seconds."""

_DURATION = re.compile(r"(?P<amount>[0-9]+(?:\.[0-9]+)?)(?P<unit>ms|s)")
_MS_PER_SECOND: Final = 1000

MAX_DURATION_MS: Final = MAX_DURATION * _MS_PER_SECOND
"""The longest duration an option takes, in the milliseconds of the wire."""

_SHOWN_DIGITS: Final = 18


def _shown(value: object) -> str:
    """Return how an error names a value, a huge integer without its digits."""
    if isinstance(value, int) and abs(value) >= 10**_SHOWN_DIGITS:
        return "a very large integer"
    return reprlib.repr(value)


def _literal_seconds(value: str) -> float:
    """Return the seconds a `"2s"` or `"500ms"` literal names."""
    match = _DURATION.fullmatch(value)
    if match is None:
        msg = f"a duration literal reads like '2s' or '500ms', got {_shown(value)}"
        raise DurationError(msg)
    seconds = float(match["amount"])
    return seconds / _MS_PER_SECOND if match["unit"] == "ms" else seconds


def parse_duration(value: object) -> float:
    """Return seconds from a number of seconds or a `"2s"` or `"500ms"` literal.

    A bare numeric string is refused, since it names no unit.
    """
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        msg = f"a duration is a number of seconds or a '2s' literal, got {value!r}"
        raise DurationError(msg)
    seconds = _literal_seconds(value) if isinstance(value, str) else value
    if not 0 <= seconds <= MAX_DURATION:
        msg = (
            "a duration is a number of seconds from 0 up to one day, got "
            f"{_shown(value)}"
        )
        raise DurationError(msg)
    return float(seconds)


def duration_ms(value: object) -> int:
    """Return a duration in the whole milliseconds the wire and the markup carry."""
    return round(parse_duration(value) * _MS_PER_SECOND)


__all__ = ["MAX_DURATION", "MAX_DURATION_MS", "duration_ms", "parse_duration"]
