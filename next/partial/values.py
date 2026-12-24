"""The arguments of a `Patches` method, settled as plain data at the call."""

import html
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from django.utils.safestring import SafeData

from next.serializers import BUILTIN, plain
from next.utils import text_of

from .errors import PatchArgumentError, PatchValueError


if TYPE_CHECKING:
    from next.pages.metadata import Text
    from next.serializers import JsonSerializer


_TEXT = "a string or a lazy string"
_NAME_SERIALIZER = (
    "Pass plain data, or name a serializer of the type in JSON_SERIALIZER."
)
_KEY_SERIALIZER = "Pass plain data, or a value the serializer= of the key writes."
_PLAIN_ONLY = "Pass plain data."


def _refusal(value: object, takes: str, where: str) -> PatchArgumentError:
    """Return the error of an argument that takes `takes` and was given `value`."""
    return PatchArgumentError(where, f"{takes}, not {type(value).__name__}")


def as_text(where: str, value: object) -> str:
    """Return the text of an argument, a lazy one evaluated in the current language."""
    text = value if type(value) is str else text_of(value)
    if text is None:
        raise _refusal(value, _TEXT, where)
    if not text.isascii():
        try:
            text.encode()
        except UnicodeEncodeError as error:
            reason = f"text UTF-8 can carry, {error}"
            raise PatchArgumentError(where, reason) from error
    return text


def _advice(serializer: "JsonSerializer | None") -> str:
    """Return what helps a value `serializer` refused, None being the project's."""
    if serializer is None:
        return _NAME_SERIALIZER
    return _PLAIN_ONLY if serializer is BUILTIN else _KEY_SERIALIZER


def as_value(
    where: str, value: object, serializer: "JsonSerializer | None" = None, key: str = ""
) -> object:
    """Return a value of the author as plain data, `key` filling the `{}` of `where`."""
    try:
        return plain(value, serializer)
    except (TypeError, ValueError) as error:
        raise PatchValueError(where.format(key), error, _advice(serializer)) from error


def as_target(where: str, target: "Mapping[str, Any]") -> dict[str, Any]:
    """Return a copy of a target as plain data, ASCII text and flags taken as given."""
    if type(target) is not dict and not isinstance(target, Mapping):
        raise _refusal(target, "a mapping", where)
    address = dict(target)
    for name, value in address.items():
        literal = value.isascii() if type(value) is str else type(value) is bool
        if not literal or type(name) is not str or not name.isascii():
            return cast("dict[str, Any]", as_value(where, address, BUILTIN))
    return address


def as_detail(where: str, detail: object) -> dict[str, Any]:
    """Return the detail of an event as a plain object, an empty one without a value."""
    if detail is None:
        return {}
    if type(detail) is not dict and isinstance(detail, Mapping):
        detail = dict(detail)
    settled = as_value(where, detail)
    if not isinstance(settled, dict):
        raise _refusal(detail, "a mapping", where)
    return settled


def unescaped(text: "Text | None") -> str | None:
    """Return head text as a plain string, decoding the entities of a safe string."""
    if text is None:
        return None
    value = str(text)
    return html.unescape(value) if isinstance(value, SafeData) else value


__all__ = ["as_detail", "as_target", "as_text", "as_value", "unescaped"]
