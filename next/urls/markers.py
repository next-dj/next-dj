"""Dependency injection markers and providers for URL-derived parameters.

`DUrl` pulls from URL kwargs and `DQuery` from `request.GET` via `next.deps`.
"""

from __future__ import annotations

import inspect
import types
from dataclasses import dataclass, replace
from functools import partial
from operator import attrgetter
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Final,
    cast,
    get_args,
    get_origin,
    override,
)

from django.http import HttpRequest

from next.caches import ROUTES, BoundedCache
from next.deps import (
    READS_NOTHING,
    ContextReads,
    DDependencyBase,
    RegisteredParameterProvider,
)
from next.deps.introspect import UNION_ORIGINS
from next.deps.markers import marker_origin, unwrap_annotated
from next.deps.objects import names_object

from .parser import (
    SUPPORTED_HINTS,
    fits,
    readable,
    route_converters,
    stock_converter,
    text_reader,
    value_type,
)


if TYPE_CHECKING:
    from collections.abc import Callable

    from next.deps.context import ResolutionContext
    from next.deps.plan import ParameterFiller

    from .parser import TextReader


@dataclass(frozen=True, slots=True)
class Segment:
    """The name of the URL segment a `DUrl` reads, kept apart from a `Literal` type."""

    name: str


class DUrl[T](DDependencyBase[T]):
    """Annotation for a captured URL path parameter with optional type coercion.

    The named forms keep a parameter bound to its segment across renames.
    """

    __slots__ = ()

    def __class_getitem__(cls, item: object) -> object:
        """Build the marker for the type, named-key, and named-key-with-type forms.

        The name travels as a `Segment`, which `get_type_hints` reads as no reference.
        """
        if isinstance(item, (str, tuple)):
            raw = item if isinstance(item, tuple) else (item,)
            args = tuple(Segment(a) if isinstance(a, str) else a for a in raw)
            return types.GenericAlias(cls, args)
        return super().__class_getitem__(item)  # type: ignore[misc]


class DQuery[T](DDependencyBase[T]):
    """Annotation marker for a `request.GET` parameter.

    A query string carries no type or arity, so the annotation supplies both.
    """

    __slots__ = ()


def _open_hint(annotation: object) -> bool:
    """Return whether `annotation` is a hint any request fits, by identity alone.

    Membership in a tuple would call `__eq__` of every generic alias it is asked about.
    """
    return (
        annotation is inspect.Parameter.empty
        or annotation is object
        or annotation is Any
    )


_ANY_VALUE: Final = (object, Any)
"""The hints any URL value fits, which take a URL kwarg as it came."""


def _request_annotation_class(annotation: object) -> type | None:
    """Return the request class an annotation names, or `None` for every other shape.

    A union mixing a request with another type is refused.
    """
    if annotation is HttpRequest:
        return HttpRequest
    if isinstance(annotation, type):
        return annotation if issubclass(annotation, HttpRequest) else None
    origin = get_origin(annotation)
    if origin in UNION_ORIGINS:
        non_none = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(non_none) == 1:
            return _request_annotation_class(non_none[0])
    elif origin is Annotated:
        return _request_annotation_class(get_args(annotation)[0])
    return None


class HttpRequestProvider(RegisteredParameterProvider):
    """Supply the current request to `request` or a parameter annotated with its class.

    A parameter named `request` needs no annotation, as the name is reserved for it.
    """

    priority = 50
    blocking = False

    @override
    def can_handle(self, param: inspect.Parameter, context: ResolutionContext) -> bool:
        """Return the static verdict, or for a subclass hint whether the request fits.

        A concrete subclass under a server serving another takes the default.
        """
        verdict = self.static_can_handle(param)
        if verdict is not None:
            return verdict
        annotated = _request_annotation_class(param.annotation)
        return annotated is not None and isinstance(context.request, annotated)

    @override
    def static_can_handle(self, param: inspect.Parameter) -> bool | None:
        """Claim `request` under a hint any request fits, and an `HttpRequest` hint.

        A subclass hint defers to the request in context, and any other hint is refused.
        """
        annotation = param.annotation
        if isinstance(annotation, str) or _open_hint(annotation):
            return param.name == "request"
        annotated = _request_annotation_class(annotation)
        if annotated is None:
            return False
        return True if annotated is HttpRequest else None

    @override
    def static_reads(self, _param: inspect.Parameter) -> ContextReads:
        """Report that filling the parameter reads nothing of the page context."""
        return READS_NOTHING

    @override
    def resolve(self, param: inspect.Parameter, context: ResolutionContext) -> object:
        """Return the request from the resolution context, or the default for none."""
        request = context.request
        if request is None and param.default is not inspect.Parameter.empty:
            return param.default
        return request

    @override
    def compile_resolve(self, param: inspect.Parameter) -> ParameterFiller:
        """Return the read of the request, or of the default when the call has none."""
        default = param.default
        if default is inspect.Parameter.empty:
            return attrgetter("request")

        def fill(context: ResolutionContext) -> object:
            request = context.request
            return default if request is None else request

        return fill


class UrlByAnnotationProvider(RegisteredParameterProvider):
    """Fill `DUrl[...]` parameters from `url_kwargs`."""

    priority = 60
    blocking = False

    @override
    def can_handle(self, param: inspect.Parameter, _context: ResolutionContext) -> bool:
        """Defer to the static verdict, which the context never changes."""
        return self.static_can_handle(param) is True

    @override
    def static_can_handle(self, param: inspect.Parameter) -> bool:
        """Settle on the annotation alone. The marker never depends on the context."""
        return marker_origin(param.annotation) is DUrl

    @override
    def static_reads(self, _param: inspect.Parameter) -> ContextReads:
        """Report that filling the parameter reads nothing of the page context."""
        return READS_NOTHING

    @override
    def resolve(self, param: inspect.Parameter, context: ResolutionContext) -> object:
        """URL value for the parameter, read as the type the annotation names."""
        return _fill_url(_compiled(_url_reading, param), context)

    @override
    def compile_resolve(self, param: inspect.Parameter) -> ParameterFiller:
        """Read the segment name, the type and the refusal off the annotation once.

        The replay is left with a lookup in `url_kwargs` and the reading itself.
        """
        return partial(_fill_url, _compiled(_url_reading, param))


def _marker_args(annotation: object) -> tuple[object, ...]:
    """Return the arguments of a marker annotation, past any `Annotated` wrapper."""
    return get_args(unwrap_annotated(annotation))


def _url_key(args: tuple[object, ...]) -> str | None:
    """Return the segment name a `DUrl` annotation carries, or `None` for no name."""
    first = args[0] if args else None
    return first.name if isinstance(first, Segment) else None


def _url_type_hint(args: tuple[object, ...]) -> object:
    """Return the type a `DUrl` annotation reads its segment as, `object` for none.

    It sits at position 0 for `DUrl[SomeType]` and position 1 when named.
    """
    hints = [arg for arg in args if not isinstance(arg, Segment)]
    return value_type(hints[0]) if hints else object


def _spelled(hint: object) -> str:
    """Return `hint` the way a message names it."""
    return hint.__name__ if isinstance(hint, type) else repr(hint)


def _refusal(marker: type, param: str, hint: object) -> str:
    """Return the message refusing a marker parameter whose type reads no text."""
    name = marker.__name__
    return (
        f'Parameter "{param}" reads its {name} value as {_spelled(hint)}, '
        f"which no text value is read as. {name} takes {SUPPORTED_HINTS}."
    )


def _url_parts(param: str, annotation: object) -> tuple[str, object]:
    """Return the segment a `DUrl` parameter reads and the type it reads it as."""
    args = _marker_args(annotation)
    return _url_key(args) or param, _url_type_hint(args)


@dataclass(frozen=True, slots=True)
class _Reading:
    """How one parameter reads its URL kwarg, compiled once into its plan entry.

    `read` is `None` for a value taken as it came and for a type no text reads as.
    """

    key: str
    name: str
    hint: object
    as_is: bool
    refusal: str | None
    read: TextReader | None
    query: bool = False
    many: bool = False


def _reading(
    key: str, name: str, hint: object, refusal: str | None, *, as_is: bool = False
) -> _Reading:
    """Return the reading of `hint`, its text reader built unless it reads nothing."""
    read = None if as_is or refusal is not None else text_reader(hint, key)
    return _Reading(key, name, hint, as_is, refusal, read)


def _url_reading(param: inspect.Parameter) -> _Reading:
    """Return the segment, the type, whether it is taken as is, and the refusal."""
    key, hint = _url_parts(param.name, param.annotation)
    as_is = hint in _ANY_VALUE
    refusal = None if as_is or readable(hint) else _refusal(DUrl, param.name, hint)
    return _reading(key, param.name, hint, refusal, as_is=as_is)


_readings: BoundedCache[tuple[object, str, int], tuple[object, _Reading]] = (
    BoundedCache(depends=(ROUTES,))
)


def _compiled(
    build: Callable[[inspect.Parameter], _Reading], param: inspect.Parameter
) -> _Reading:
    """Return `build(param)` memoised by the name and the annotation object it reads.

    Keyed by identity, as equal `Literal` hints may list their choices in another order.
    """
    annotation = param.annotation
    key = (build, param.name, id(annotation))
    held = _readings.get(key)
    if held is not None:
        return held[1]
    reading = build(param)
    # Held with its entry, the annotation keeps its id from naming another object.
    _readings[key] = (annotation, reading)
    return reading


def _fill_url(reading: _Reading, context: ResolutionContext) -> object:
    """Return the URL kwarg a `DUrl` reading names, read as its type."""
    raw = context.url_kwargs.get(reading.key)
    if raw is None or reading.as_is:
        return raw
    return _read_segment(raw, reading, context)


def _query_parts(annotation: object) -> tuple[object, bool]:
    """Return the type a `DQuery` parameter reads each value as, and whether many."""
    args = _marker_args(annotation)
    hint = value_type(args[0]) if args else str
    if get_origin(hint) is not list and hint is not list:
        return hint, False
    inner = get_args(hint)
    return (value_type(inner[0]) if inner else str), True


def marker_refusal(
    param: inspect.Parameter, converted: frozenset[str] = frozenset()
) -> str | None:
    """Return why a `DUrl` or `DQuery` parameter reads no value, None when it does.

    A `DUrl` segment in `converted` comes from a project converter, so any type may fit.
    """
    origin = marker_origin(param.annotation)
    if origin is DUrl:
        key, hint = _url_parts(param.name, param.annotation)
        if key in converted or hint in _ANY_VALUE:
            return None
    elif origin is DQuery:
        hint = _query_parts(param.annotation)[0]
    else:
        return None
    if readable(hint):
        return None
    return _refusal(cast("type", origin), param.name, hint)


def query_reading(param: inspect.Parameter) -> tuple[object, bool]:
    """Return the type and the arity of a `DQuery` parameter, refusing an unread one."""
    hint, many = _query_parts(param.annotation)
    if not readable(hint):
        msg = _refusal(DQuery, param.name, hint)
        raise TypeError(msg)
    return hint, many


def _kwarg_hint(annotation: object) -> object:
    """Return the type a parameter reads its URL kwarg as, `object` unannotated."""
    return object if annotation is inspect.Parameter.empty else value_type(annotation)


def _kwarg_refusal(param: str, hint: object) -> str:
    """Return the message refusing a parameter reading a URL kwarg as no text reads."""
    return (
        f'Parameter "{param}" reads the URL kwarg of its name as '
        f"{_spelled(hint)}, which no text value is read as. A URL kwarg read by name "
        f"takes {SUPPORTED_HINTS}, or no annotation for the value as it came."
    )


def kwarg_refusal(
    param: inspect.Parameter, converted: frozenset[str] = frozenset()
) -> str | None:
    """Return why a parameter reads no value from the URL kwarg of its name, or None.

    A kwarg in `converted` comes from a project converter, so any type may fit it.
    """
    if marker_origin(param.annotation) is DQuery or param.name in converted:
        return None
    hint = _kwarg_hint(param.annotation)
    if hint in _ANY_VALUE or readable(hint):
        return None
    return _kwarg_refusal(param.name, hint)


def _kwarg_reading(param: inspect.Parameter) -> _Reading:
    """Return the reading of the URL kwarg a parameter takes by its name.

    A `DQuery` refusal is raised before any reading, a plain one only for a text value.
    """
    name = param.name
    annotation = param.annotation
    if marker_origin(annotation) is DQuery:
        hint, many = _query_parts(annotation)
        refusal = None if readable(hint) else _refusal(DQuery, name, hint)
        return replace(_reading(name, name, hint, refusal), query=True, many=many)
    hint = _kwarg_hint(annotation)
    as_is = hint in _ANY_VALUE
    refusal = None if as_is or readable(hint) else _kwarg_refusal(name, hint)
    return _reading(name, name, hint, refusal, as_is=as_is)


def _project_converter(key: str, context: ResolutionContext) -> tuple[str, str] | None:
    """Return the route and the converter of the project that built the kwarg `key`."""
    match = getattr(context.request, "resolver_match", None)
    if match is None:
        return None
    converter = route_converters(match.route).get(key)
    if converter is None or stock_converter(converter):
        return None
    return match.route, converter


def _read_segment(raw: object, reading: _Reading, context: ResolutionContext) -> object:
    """Read a URL kwarg as the type of `reading`, a value that already fits it as it is.

    Any other value is read from its text, unless a project converter built it.
    """
    hint = reading.hint
    if isinstance(raw, str):
        text = raw
    elif fits(raw, hint):
        return raw
    else:
        key = reading.key
        built = _project_converter(key, context)
        if built is not None:
            route, converter = built
            msg = (
                f'Parameter "{reading.name}" reads URL kwarg "{key}" as '
                f'{_spelled(hint)}, but the "{converter}" converter of the "{route}" '
                f"route hands it a {type(raw).__name__}."
            )
            raise TypeError(msg)
        text = str(raw)
    if reading.read is None:
        raise TypeError(reading.refusal)
    return reading.read(text)


class UrlKwargsProvider(RegisteredParameterProvider):
    """Fill parameters by name from `url_kwargs`, a `DObject` one never."""

    priority = 70
    blocking = False

    @override
    def can_handle(self, param: inspect.Parameter, context: ResolutionContext) -> bool:
        """Return True when `url_kwargs` contains this parameter name."""
        return param.name in context.url_kwargs and not names_object(param.annotation)

    @override
    def static_can_handle(self, param: inspect.Parameter) -> bool | None:
        """Rule out a `DObject` annotation, whose raw kwarg is the unscoped pk."""
        return False if names_object(param.annotation) else None

    @override
    def static_reads(self, _param: inspect.Parameter) -> ContextReads:
        """Report that filling the parameter reads nothing of the page context."""
        return READS_NOTHING

    @override
    def resolve(self, param: inspect.Parameter, context: ResolutionContext) -> object:
        """Return the URL value of the parameter, read as its annotation."""
        return _fill_kwarg(_compiled(_kwarg_reading, param), context)

    @override
    def compile_resolve(self, param: inspect.Parameter) -> ParameterFiller:
        """Read the type off the annotation once, for the calls that find the kwarg."""
        return partial(_fill_kwarg, _compiled(_kwarg_reading, param))


def _fill_kwarg(reading: _Reading, context: ResolutionContext) -> object:
    """Return the URL kwarg of the parameter name, read as the type of `reading`.

    A `DQuery[list[T]]` parameter takes the one value a segment captures as a list.
    """
    raw = context.url_kwargs.get(reading.key)
    if raw is None or reading.as_is:
        return raw
    if reading.query and reading.refusal is not None:
        raise TypeError(reading.refusal)
    value = _read_segment(raw, reading, context)
    return [value] if reading.many else value


class QueryParamProvider(RegisteredParameterProvider):
    """Resolve `DQuery[...]` parameters from `request.GET`."""

    priority = 80
    blocking = False

    @override
    def can_handle(self, param: inspect.Parameter, _context: ResolutionContext) -> bool:
        """Defer to the static verdict, which the context never changes."""
        return self.static_can_handle(param)

    @override
    def static_can_handle(self, param: inspect.Parameter) -> bool:
        """Claim every `DQuery[...]` annotation. A call without a request reads none."""
        return marker_origin(param.annotation) is DQuery

    @override
    def static_reads(self, _param: inspect.Parameter) -> ContextReads:
        """Report that filling the parameter reads nothing of the page context."""
        return READS_NOTHING

    @override
    def resolve(self, param: inspect.Parameter, context: ResolutionContext) -> object:
        """Pull the value from `request.GET` and coerce it to the annotated type."""
        return self.compile_resolve(param)(context)

    @override
    def compile_resolve(self, param: inspect.Parameter) -> ParameterFiller:
        """Read the type and the arity off the annotation once, refusing an unread type.

        A non-text type takes an empty value as missing, as no such value is empty.
        """
        hint, many = query_reading(param)
        name = param.name
        textual = hint is str
        read = text_reader(hint, name)

        def fill(context: ResolutionContext) -> object:
            request = context.request
            if request is None:
                return _missing(param)
            if many:
                return _resolve_multi(request, param, read)
            raw = request.GET.get(name)
            if raw is None or not (raw or textual):
                return _missing(param)
            return read(raw)

        return fill


def _missing(param: inspect.Parameter) -> object:
    """Return the param default or `None` for a key `request.GET` gives no value."""
    return param.default if param.default is not inspect.Parameter.empty else None


def _resolve_multi(
    request: HttpRequest, param: inspect.Parameter, read: TextReader
) -> object:
    """Resolve a `DQuery[list[T]]` parameter from repeated query-string keys.

    One value is ambiguous between three spellings, so the others are read only then.
    """
    raw_list = request.GET.getlist(param.name)
    if len(raw_list) <= 1:
        raw_list = _expand_multi_value(request, param.name, raw_list)
    if not raw_list and param.default is not inspect.Parameter.empty:
        return param.default
    return [read(value) for value in raw_list]


def _expand_multi_value(request: HttpRequest, name: str, plain: list[str]) -> list[str]:
    """Return values for `name` after considering the bracket and comma forms.

    `plain` carries at most one element here, which leaves room for the other spellings.
    """
    only = plain[0] if plain else ""
    if not only:
        return request.GET.getlist(f"{name}[]")
    if "," in only:
        return [segment for segment in only.split(",") if segment]
    return plain


def get_multi_values(request: HttpRequest, name: str) -> list[str]:
    """Return every value `name` carries in `request.GET`.

    The three spellings of a repeated key are read in turn into one list.
    """
    plain = request.GET.getlist(name)
    if len(plain) > 1:
        return plain
    return _expand_multi_value(request, name, plain)


__all__ = [
    "DQuery",
    "DUrl",
    "HttpRequestProvider",
    "QueryParamProvider",
    "UrlByAnnotationProvider",
    "UrlKwargsProvider",
    "get_multi_values",
    "kwarg_refusal",
    "marker_refusal",
]
