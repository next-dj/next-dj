"""Map bracket segments in file-based URL paths to Django converters.

`[name]` maps to `<str:name>`, `[int:id]` to `<int:id>` and `[[args]]` to `<path:args>`.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
from types import MappingProxyType
from typing import (
    TYPE_CHECKING,
    Annotated,
    ClassVar,
    Final,
    Literal,
    cast,
    get_args,
    get_origin,
)
from uuid import UUID

from django.urls.converters import DEFAULT_CONVERTERS, get_converters

from next.caches import pure_cache
from next.deps import RESERVED_KEYS
from next.deps.context import RECEIVER_NAMES
from next.deps.introspect import union_arms
from next.utils import ROUTE_BRACKET_PATTERN, normalise_route_name

from .errors import (
    DuplicateURLParameterError,
    InvalidURLParameterError,
    ParameterValueError,
    ReservedURLParameterError,
    URLParameterError,
)
from .regex import PARAMETER


if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


# A callable parameter of one of these names never receives a URL value of that name.
RESERVED_ROUTE_NAMES: Final[frozenset[str]] = RESERVED_KEYS | RECEIVER_NAMES


_TRUE_WORDS: Final = ("1", "true", "yes", "on")
_FALSE_WORDS: Final = ("0", "false", "no", "off")


def _coerce_bool(text: str) -> bool:
    """Return the bool `text` spells by its words, refusing a word outside both sets."""
    word = text.lower()
    if word in _TRUE_WORDS:
        return True
    if word in _FALSE_WORDS:
        return False
    msg = f"{text!r} spells no bool."
    raise ValueError(msg)


_COERCERS: dict[type, Callable[[str], object]] = {
    str: str,
    int: int,
    bool: _coerce_bool,
    float: float,
    UUID: UUID,
    Decimal: Decimal,
    datetime: datetime.fromisoformat,
    date: date.fromisoformat,
}


def value_type(hint: object) -> object:
    """Return the type `hint` reads as, past `Annotated` and a union with `None`."""
    origin = get_origin(hint)
    if origin is Annotated:
        return value_type(get_args(hint)[0])
    arms = union_arms(hint)
    if arms is not None:
        kept = [arg for arg in arms if arg is not type(None)]
        if len(kept) == 1:
            return value_type(kept[0])
    return hint


SUPPORTED_HINTS: Final = (
    "str, int, bool, float, UUID, Decimal, date, datetime, an Enum, or a Literal of "
    "str, int or bool values"
)
"""The types a text value is read as, spelled for the messages that refuse another."""

_LITERAL_TYPES: Final = (str, int, bool)


def readable(hint: object) -> bool:
    """Return whether a text value can be read as `hint`, past a union with `None`."""
    hint = value_type(hint)
    if isinstance(hint, type):
        return hint in _COERCERS or issubclass(hint, Enum)
    if get_origin(hint) is Literal:
        return all(type(choice) in _LITERAL_TYPES for choice in get_args(hint))
    return False


def _spells(text: str, choice: object) -> bool:
    """Return whether `text` spells the `Literal` choice, a bool by its words."""
    if isinstance(choice, bool):
        return text.lower() in (_TRUE_WORDS if choice else _FALSE_WORDS)
    return text == str(choice)


def _chosen(text: str, hint: object, name: str) -> object:
    """Return the `Literal` choice `text` spells, refusing a value outside the set."""
    for choice in get_args(hint):
        if _spells(text, choice):
            return choice
    raise ParameterValueError(name, hint)


def _member(text: str, hint: type[Enum], name: str) -> Enum:
    """Return the member of `hint` whose value `text` spells, refusing any other."""
    for member in hint:
        if str(member.value) == text:
            return member
    raise ParameterValueError(name, hint)


def _coerce_url_value(text: str, hint: object, name: str) -> object:
    """Read `text` as a `hint` that `readable` accepts, refusing a misfit as `name`."""
    if not isinstance(hint, type):
        return _chosen(text, hint, name)
    coercer = _COERCERS.get(hint)
    if coercer is None:
        return _member(text, cast("type[Enum]", hint), name)
    try:
        return coercer(text)
    except (ValueError, InvalidOperation) as error:
        raise ParameterValueError(name, hint) from error


def fits(value: object, hint: object) -> bool:
    """Return whether a value a path converter built already is `hint`, as it stands."""
    hint = value_type(hint)
    arms = union_arms(hint)
    if arms is not None:
        return any(fits(value, arm) for arm in arms)
    if isinstance(hint, type):
        return isinstance(value, hint)
    if get_origin(hint) is Literal:
        return any(
            type(choice) is type(value) and choice == value for choice in get_args(hint)
        )
    return False


@pure_cache()
def route_converters(route: str) -> Mapping[str, str]:
    """Return the converter each kwarg of a `path()` route names, `str` when bare."""
    return MappingProxyType(
        {
            found["parameter"]: found["converter"] or "str"
            for found in PARAMETER.finditer(route)
        }
    )


def stock_converter(name: str) -> bool:
    """Return whether `name` is a converter Django ships that no project replaced."""
    stock = DEFAULT_CONVERTERS.get(name)
    return stock is not None and get_converters().get(name) is stock


def converted_kwargs(route: str) -> frozenset[str]:
    """Return the kwargs of `route` a converter other than Django's own builds."""
    return frozenset(
        name
        for name, converter in route_converters(route).items()
        if not stock_converter(converter)
    )


class URLPatternParser:
    """Map bracket segments in a file-based path to Django path converters.

    `url_path` is a logical trail of directory names, empty for the tree root.
    """

    parameter_error: ClassVar[type[URLParameterError]] = URLParameterError

    _bracket_pattern: ClassVar[re.Pattern[str]] = ROUTE_BRACKET_PATTERN

    def parse_url_pattern(self, url_path: str) -> tuple[str, dict[str, str]]:
        """Return the Django path string and parameter names for `url_path`."""
        parameters: dict[str, str] = {}
        wildcard_seen = False

        def _convert(match: re.Match[str]) -> str:
            nonlocal wildcard_seen
            wild = match.group("wild")
            if wild is not None:
                name = self._route_name(wild, url_path)
                if wildcard_seen or name in parameters:
                    raise DuplicateURLParameterError(name, url_path)
                wildcard_seen = True
                parameters[name] = name
                return f"<path:{name}>"
            param_name, param_type = self._parse_param_name_and_type(
                match.group("param")
            )
            name = self._route_name(param_name, url_path)
            if name in parameters:
                raise DuplicateURLParameterError(name, url_path)
            parameters[name] = name
            return f"<{param_type}:{name}>"

        django_pattern = self._bracket_pattern.sub(_convert, url_path)

        if django_pattern and not django_pattern.endswith("/"):
            django_pattern = f"{django_pattern}/"

        return django_pattern, parameters

    def duplicate_parameter_names(self, url_path: str) -> list[str]:
        """Return normalised bracket names repeated within `url_path`.

        Lets diagnostics name every duplicate where `parse_url_pattern` raises on one.
        """
        seen: set[str] = set()
        duplicates: list[str] = []
        for match in self._bracket_pattern.finditer(url_path):
            wild = match.group("wild")
            if wild is not None:
                name = normalise_route_name(wild)
            else:
                raw_name, _ = self._parse_param_name_and_type(match.group("param"))
                name = normalise_route_name(raw_name)
            if name in seen and name not in duplicates:
                duplicates.append(name)
            seen.add(name)
        return duplicates

    def _route_name(self, raw_name: str, url_path: str) -> str:
        """Return the Django route name for a bracket name, refusing a bad one."""
        name = normalise_route_name(raw_name)
        if not name.isidentifier():
            raise InvalidURLParameterError(name, url_path)
        if name in RESERVED_ROUTE_NAMES:
            raise ReservedURLParameterError(name, url_path)
        return name

    def _parse_param_name_and_type(self, param_str: str) -> tuple[str, str]:
        """Split bracket text into a name and converter label (default `str`)."""
        if ":" in param_str:
            type_name, param_name = param_str.split(":", 1)
            return param_name.strip(), type_name.strip()
        return param_str.strip(), "str"

    _name_sep_pattern: ClassVar[re.Pattern[str]] = re.compile(r"[/\[\]:\-_]+")

    def prepare_url_name(self, url_path: str) -> str:
        """Python-safe name for `reverse` from a filesystem-style `url_path`."""
        return self._name_sep_pattern.sub("_", url_path).strip("_")


default_url_parser: URLPatternParser = URLPatternParser()


__all__ = [
    "RESERVED_ROUTE_NAMES",
    "SUPPORTED_HINTS",
    "DuplicateURLParameterError",
    "InvalidURLParameterError",
    "ReservedURLParameterError",
    "URLParameterError",
    "URLPatternParser",
    "converted_kwargs",
    "default_url_parser",
    "fits",
    "readable",
    "route_converters",
    "stock_converter",
]
