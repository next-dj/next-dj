"""Strict JSON for the browser and the serializer a project writes its values with."""

from __future__ import annotations

import importlib
import json
import math
import re
from abc import abstractmethod
from typing import (
    TYPE_CHECKING,
    Any,
    Final,
    NoReturn,
    Protocol,
    override,
    runtime_checkable,
)

from django.core.serializers.json import DjangoJSONEncoder

from next.backends import build_setting
from next.caches import FRAMEWORK, Lazy, pure_cache


if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType


@runtime_checkable
class JsonSerializer(Protocol):
    """Write a value of the project as JSON the client runtime reads.

    The contract is one method, so a custom type needs no Django encoder extension.
    """

    @abstractmethod
    def dumps(self, value: object) -> str:
        """Return the JSON text of `value`."""


def _strict(encoder: type[json.JSONEncoder]) -> json.JSONEncoder:
    """Return a compact `encoder` that writes UTF-8 and refuses NaN and Infinity."""
    return encoder(separators=(",", ":"), ensure_ascii=False, allow_nan=False)


_PLAIN: Final = _strict(json.JSONEncoder)
_DJANGO: Final = _strict(DjangoJSONEncoder)


class DjangoJsonSerializer:
    """Write values with Django's `DjangoJSONEncoder`, the default of a project."""

    def dumps(self, value: object) -> str:
        """Return the compact JSON text of `value`."""
        return _DJANGO.encode(value)


class PydanticJsonSerializer:
    """Write pydantic models as `model_dump` gives them and the rest as Django does."""

    def __init__(self) -> None:
        """Require the optional pydantic package, reporting its absence."""
        pydantic = pydantic_library()
        if pydantic is None:
            msg = (
                "PydanticJsonSerializer requires the pydantic package. "
                "Install it or name another class in JSON_SERIALIZER."
            )
            raise ImportError(msg)
        self._encoder = _pydantic_encoder(pydantic)

    def dumps(self, value: object) -> str:
        """Return the compact JSON text of `value` with every model unwrapped."""
        return self._encoder.encode(value)


@pure_cache()
def pydantic_library() -> ModuleType | None:
    """Return the `pydantic` module, `None` when it does not import."""
    try:
        return importlib.import_module("pydantic")
    except ImportError:
        return None


@pure_cache()
def _pydantic_encoder(module: ModuleType) -> json.JSONEncoder:
    """Return the encoder unwrapping `BaseModel` of `module`, built once per module."""
    base_model = module.BaseModel

    class _PydanticAwareEncoder(DjangoJSONEncoder):
        """Fallback encoder that unwraps pydantic `BaseModel` instances."""

        @override
        def default(self, o: object) -> object:
            """Dump `BaseModel` subclasses via `model_dump` before deferring."""
            if isinstance(o, base_model):
                return o.model_dump(mode="json")
            return super().default(o)

    return _strict(_PydanticAwareEncoder)


_SHIPPED: Final = frozenset({DjangoJsonSerializer, PydanticJsonSerializer})
"""The classes that write plain data as it is, unlike one a project derives."""

BUILTIN: Final[JsonSerializer] = DjangoJsonSerializer()
"""The serializer of the keys the framework owns, which no setting replaces."""


def _configured() -> JsonSerializer:
    """Build the serializer `JSON_SERIALIZER` names."""
    return build_setting(
        "JSON_SERIALIZER",
        base=JsonSerializer,
        shipped=DjangoJsonSerializer,
        base_path="next.serializers.JsonSerializer",
    )


_SERIALIZER: Final[Lazy[JsonSerializer]] = Lazy(_configured, depends=(FRAMEWORK,))


def resolve_serializer() -> JsonSerializer:
    """Return the serializer `JSON_SERIALIZER` names, built once per settings reload."""
    return _SERIALIZER.get()


def _constant(name: str) -> NoReturn:
    """Refuse the `NaN`, `Infinity` or `-Infinity` that `json` reads as a number."""
    msg = f"{name} is not JSON"
    raise ValueError(msg)


def _finite(text: str) -> float:
    """Return the float `text` writes, refusing one that overflows to Infinity."""
    number = float(text)
    if math.isinf(number):
        msg = "A number past the range of a float is no JSON the framework can write"
        raise ValueError(msg)
    return number


_READER: Final = json.JSONDecoder(parse_constant=_constant, parse_float=_finite)
_ESCAPED_SURROGATE: Final = re.compile(r"\\u[dD][89a-fA-F]")
_TOO_DEEP: Final = "The value nests too deep for JSON"

MAX_DEPTH: Final = 500
"""The most lists and dicts one value nests, so every message around it still fits."""

_DATA_DEPTH: Final = 2 * MAX_DEPTH
_SCALARS: Final = frozenset({str, int, float, bool, type(None)})
"""The types most values hold, told apart from a container at one lookup."""

_COPIED_DEPTH: Final = 32
"""The nesting `_copied` walks, past which JSON tells a deep value from a cycle."""

_COPIED_INT: Final = 2**63
"""The bound of an int `_copied` takes, as the interpreter caps the digits it writes."""


def _require_utf8(text: str) -> None:
    """Raise `UnicodeEncodeError` for a lone surrogate, which UTF-8 cannot carry."""
    if not text.isascii():
        text.encode()


def _shallow(text: str, limit: int) -> bool:
    """Whether `text` opens too few lists and dicts to nest past `limit`."""
    return len(text) <= limit or text.count("[") + text.count("{") <= limit


def _require_depth(data: object, limit: int) -> None:
    """Raise when `data` nests more than `limit` lists and dicts, level by level."""
    level: list[Any] = [[data]]
    for _ in range(limit + 1):
        level = [
            child
            for item in level
            for child in (item.values() if isinstance(item, dict) else item)
            if type(child) not in _SCALARS and isinstance(child, dict | list | tuple)
        ]
        if not level:
            return
    raise ValueError(_TOO_DEEP)


class _NotPlainError(Exception):
    """Raised by `_copied` for a value only its JSON text can settle or refuse."""


def _is_scalar(value: object) -> bool:
    """Whether `value` is its own copy, a lone surrogate in a text raising."""
    if type(value) is str:
        return value.isascii() or bool(value.encode())
    if type(value) is int:
        return -_COPIED_INT < value < _COPIED_INT
    if type(value) is float:
        return math.isfinite(value)
    return value is None or value is True or value is False


def _copied(value: object, depth: int = _COPIED_DEPTH) -> object:
    """Return the data `value` reads back as once written, without writing it."""
    if depth and type(value) is dict:
        for key in value:
            if type(key) is not str or not (key.isascii() or key.encode()):
                raise _NotPlainError
        return {
            key: item if _is_scalar(item) else _copied(item, depth - 1)
            for key, item in value.items()
        }
    if depth and (type(value) is list or type(value) is tuple):
        return [
            item if _is_scalar(item) else _copied(item, depth - 1) for item in value
        ]
    if _is_scalar(value):
        return value
    raise _NotPlainError


def _written(write: Callable[[object], str], value: object) -> str:
    """Return the text of `value`, one past the interpreter's recursion a ValueError."""
    try:
        return write(value)
    except RecursionError as error:
        raise ValueError(_TOO_DEEP) from error


def _read(text: str, limit: int) -> object:
    """Return the data of strict JSON `text` that nests at most `limit` deep."""
    try:
        data: object = _READER.decode(text)
    except RecursionError as error:
        raise ValueError(_TOO_DEEP) from error
    if not _shallow(text, limit):
        _require_depth(data, limit)
    _require_utf8(text)
    if "\\u" in text and _ESCAPED_SURROGATE.search(text) is not None:
        # A pair decodes to one character, so only a half left alone fails to encode.
        _require_utf8(dumps(data))
    return data


def dumps(data: object) -> str:
    """Return the compact JSON text of plain `data`, the one form the wire carries."""
    return _written(_PLAIN.encode, data)


def loads(text: str) -> object:
    """Return the data of `text`, a ValueError for what strict JSON does not carry.

    That is NaN, Infinity, a lone surrogate and nesting past twice `MAX_DEPTH`.
    """
    return _read(text, _DATA_DEPTH)


def encode(value: object, serializer: JsonSerializer) -> str:
    """Return the text `serializer` writes for `value`, refusing what JSON cannot carry.

    The shipped classes refuse NaN as they write, so only another one is read back, and
    a long text of pydantic models, whose nesting the value alone does not show.
    """
    text = _written(serializer.dumps, value)
    kind = type(serializer)
    if kind is DjangoJsonSerializer:
        if not _shallow(text, MAX_DEPTH):
            _require_depth(value, MAX_DEPTH)
        _require_utf8(text)
    elif kind is PydanticJsonSerializer and _shallow(text, MAX_DEPTH):
        _require_utf8(text)
    else:
        _read(text, MAX_DEPTH)
    return text


def plain(value: object, serializer: JsonSerializer | None = None) -> object:
    """Return a copy of `value` as plain data, written by the project serializer.

    The copy fixes the text of a lazy string and shares nothing with the value.
    """
    active = resolve_serializer() if serializer is None else serializer
    if type(active) in _SHIPPED:
        try:
            return _copied(value)
        except _NotPlainError:
            pass
    return _read(_written(active.dumps, value), MAX_DEPTH)


def detach(data: object) -> object:
    """Return a copy of plain `data`, refusing what `dumps` or `loads` refuses."""
    try:
        return _copied(data)
    except _NotPlainError:
        pass
    return loads(dumps(data))


__all__ = [
    "BUILTIN",
    "MAX_DEPTH",
    "DjangoJsonSerializer",
    "JsonSerializer",
    "PydanticJsonSerializer",
    "detach",
    "dumps",
    "encode",
    "loads",
    "plain",
    "resolve_serializer",
]
