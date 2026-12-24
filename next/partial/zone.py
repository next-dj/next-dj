"""Zone template tag, its node, and the standalone zone-body renderable."""

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast, override

from django.template import Library, TemplateSyntaxError
from django.template.base import FilterExpression, Node, NodeList, Template, Variable
from django.template.engine import Engine
from django.utils.html import format_html
from django.utils.safestring import SafeString
from django.utils.text import unescape_string_literal

from next import djx
from next.assets.collector import require_bundle
from next.assets.runtime import RELOAD_CHUNK_KEY
from next.boundaries.stash import stash_markup, stashing
from next.conf.durations import MAX_DURATION, parse_duration
from next.conf.settings import fail_loudly
from next.diagnostics import FailureLog
from next.errors import DurationError
from next.pages.layouts import ZONE, enclosed, request_response_id
from next.pages.skeletons import render_skeleton, zone_skeleton
from next.reads import Reading, Reads, read_names
from next.seeding import REQUEST_KEY, TEMPLATE_PATH_KEY
from next.serializers import encode, resolve_serializer
from next.utils import child_nodelists
from next.wire import CURRENT_ATTR

from .headers import SLUG
from .keys import (
    FOCUS_ATTR,
    MATCH_ATTR,
    NAV_ATTR,
    PERSIST_ATTR,
    PREFETCH_ATTR,
    PRESS_ATTR,
    RESERVE_ATTR,
    ROUTER_ATTR,
    SCROLL_ATTR,
    SCROLL_REGION_ATTR,
    TOASTS_ATTR,
)


if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from django.template.base import Origin, Parser, Token
    from django.template.context import Context


register = Library()

ZONE_ATTR = "data-next-zone"
POLL_ATTR = "data-next-poll"
CLOSE_ATTR = "data-next-close"
RELOAD_ATTR = "data-next-reload"
DELAY_ATTR = "data-next-delay"

KEEP: Final = "keep"
LOADING: Final = "loading"
DEFAULT_DELAY_MS: Final = 150

_DEFAULT_TAG = "div"
_ZONE_NAME_INDEX = 1
_END_ZONE = ("endzone",)
_RELOADS: Final = (KEEP, LOADING)
_TAG_KWARG = "tag"
_POLL_KWARG = "poll"
_CLOSE_KWARG = "close"
_RELOAD_KWARG = "reload"
_DELAY_KWARG = "delay"
_STASHED: Final = "next.zone.stashed"
_KWARGS: Final = (_TAG_KWARG, _RELOAD_KWARG, _DELAY_KWARG)
_MS_PER_SECOND: Final = 1000
MIN_POLL_MS: Final = 1000
"""The shortest poll interval of a zone in milliseconds."""
MAX_POLL_MS: Final = MAX_DURATION * _MS_PER_SECOND
"""The longest poll interval of a zone in milliseconds, the longest duration."""

_failures = FailureLog(logging.getLogger(__name__))
_GLOBAL_ATTRS: Final = frozenset(
    {
        "accesskey",
        "autocapitalize",
        "autocorrect",
        "autofocus",
        "class",
        "contenteditable",
        "dir",
        "draggable",
        "enterkeyhint",
        "hidden",
        "id",
        "inert",
        "inputmode",
        "is",
        "itemid",
        "itemprop",
        "itemref",
        "itemscope",
        "itemtype",
        "lang",
        "popover",
        "role",
        "slot",
        "spellcheck",
        "style",
        "tabindex",
        "title",
        "translate",
        "writingsuggestions",
    }
)
_PREFIXED_ATTR = re.compile(r"(?:aria|data)-[a-z0-9][a-z0-9._-]*")
_RESERVED_ATTR_PREFIX: Final = "data-next-"
_OFF: Final = "off"
_AUTHOR_ATTRS: Final = frozenset(
    {
        CURRENT_ATTR,
        FOCUS_ATTR,
        MATCH_ATTR,
        NAV_ATTR,
        PERSIST_ATTR,
        PREFETCH_ATTR,
        PRESS_ATTR,
        RESERVE_ATTR,
        ROUTER_ATTR,
        SCROLL_ATTR,
        SCROLL_REGION_ATTR,
        TOASTS_ATTR,
    }
)
"""The hand-written `data-next-*` names the runtime reads on any element.

The runtime never writes them on a zone wrapper, and only reserve tunes a zone reload.
"""


def _literal(raw: str, subject: str) -> str:
    """Return the text of a quoted tag literal, refusing anything unquoted.

    An unquoted value is a template variable, whose name would silently replace it.
    """
    try:
        return unescape_string_literal(raw).strip()
    except ValueError as error:
        msg = (
            f"{{% zone %}} {subject} must be a quoted literal, got {raw!r}. "
            "Template variables are not read."
        )
        raise TemplateSyntaxError(msg) from error


def _wrap_zone(tag: str, name: str, body: str, *, extra: str = "") -> SafeString:
    """Return the addressable wrapper element around a rendered zone body.

    A non-empty `extra` carries its own leading space, so the plain wrapper has none.
    """
    return SafeString(f'<{tag} {ZONE_ATTR}="{name}"{extra}>{body}</{tag}>')


@dataclass(frozen=True, slots=True)
class ZoneOptions:
    """Compile-time rendering options of one zone.

    Both render paths derive wrapper attributes from it, so they cannot diverge.
    """

    tag: str = _DEFAULT_TAG
    poll: int | FilterExpression | None = None
    """The poll interval in milliseconds, or the expression each render resolves."""
    close: str | float | FilterExpression | None = None
    """The result that closes the layer holding the zone, or the expression for it.

    It joins the wrapper once the body rendered, so an error UI never closes the layer.
    """
    reload: str = KEEP
    delay: int | None = None
    html: str = ""
    """The author's HTML attributes of the wrapper, escaped once at compile time."""
    fixed: str = field(init=False, repr=False, compare=False)
    """The wrapper attributes every render writes, the defaults left unwritten."""

    def __post_init__(self) -> None:
        """Join the wrapper attributes known at compile time once."""
        attrs = f' {POLL_ATTR}="{self.poll}"' if isinstance(self.poll, int) else ""
        if self.reload == LOADING:
            attrs += f' {RELOAD_ATTR}="{LOADING}"'
        if self.delay is not None:
            attrs += f' {DELAY_ATTR}="{self.delay}"'
        object.__setattr__(self, "fixed", attrs + self.html)

    @property
    def reads(self) -> frozenset[str]:
        """Return the context names the `poll=` and `close=` expressions read."""
        return read_names((self.poll, self.close))

    @property
    def declared_attrs(self) -> str:
        """Wrapper attributes a template analysis reads, resolved values left empty."""
        attrs = self.fixed if self.close is None else f'{self.fixed} {CLOSE_ATTR}=""'
        if isinstance(self.poll, FilterExpression):
            return f' {POLL_ATTR}=""{attrs}'
        return attrs

    def attrs_for(self, name: str, origin: "Origin | None", context: "Context") -> str:
        """Return the wrapper attributes of zone `name` in one render but its close."""
        if not isinstance(self.poll, FilterExpression):
            return self.fixed
        ms = _resolved_poll(name, origin, self.poll, context)
        return self.fixed if ms is None else f' {POLL_ATTR}="{ms}"{self.fixed}'

    def close_for(self, name: str, origin: "Origin | None", context: "Context") -> str:
        """Return the `data-next-close` attribute of zone `name` in one render."""
        if self.close is None:
            return ""
        return _close_attr(name, origin, self.close, context)


def _resolved_poll(
    name: str, origin: "Origin | None", expression: FilterExpression, context: "Context"
) -> int | None:
    """Return the poll interval `poll=` of zone `name` resolves to, `None` for none.

    A missing variable resolves to `None`, whatever `string_if_invalid` the engine sets.
    """
    value = expression.resolve(context, ignore_failures=True)
    if value is None or value == "":
        return None
    try:
        return _poll_ms(value)
    except DurationError as error:
        if fail_loudly():
            msg = f'{{% zone "{name}" %}} poll= refuses its value, {error}.'
            raise TemplateSyntaxError(msg) from error
        _failures.warn(
            ("poll", str(origin), name),
            '{%% zone "%s" %%} poll= refuses its value, %s. The zone renders unpolled.',
            name,
            error,
        )
        return None


def _poll_ms(value: object) -> int:
    """Return a poll interval in whole milliseconds, from seconds or a `"5s"` text."""
    ms = round(parse_duration(value) * _MS_PER_SECOND)
    if ms < MIN_POLL_MS:
        msg = f"a poll interval is at least {MIN_POLL_MS}ms, got {ms}ms"
        raise DurationError(msg)
    return ms


def _close_attr(
    name: str,
    origin: "Origin | None",
    close: str | float | FilterExpression,
    context: "Context",
) -> str:
    """Return the `data-next-close` attribute `close=` of zone `name` writes, or none.

    `None`, `""` and `False` leave the layer open, while `0` closes it with its value.
    """
    value: object
    if isinstance(close, FilterExpression):
        value = close.resolve(context, ignore_failures=True)
    else:
        value = close
    if value is None or value is False or value == "":
        return ""
    try:
        encoded = encode(value, resolve_serializer())
    except (TypeError, ValueError) as error:
        if fail_loudly():
            msg = f'{{% zone "{name}" %}} close= cannot serialize its value, {error}.'
            raise TemplateSyntaxError(msg) from error
        _failures.warn(
            ("close", str(origin), name),
            '{%% zone "%s" %%} close= cannot serialize its value, %s. The zone '
            "renders without closing its layer.",
            name,
            error,
        )
        return ""
    return format_html(' {}="{}"', CLOSE_ATTR, encoded)


class _BodyRender:
    """One render of a zone body, its wrapper attributes resolved first.

    A boundary `around` the render contains a failing wrapper expression like the body.
    """

    __slots__ = ("attrs", "context", "name", "options", "page_template", "partial")

    def __init__(
        self,
        partial: "ZonePartial",
        name: str,
        options: ZoneOptions,
        context: "Context",
        page_template: Template | None,
    ) -> None:
        """Hold one render, the fixed attributes standing until a call resolves them."""
        self.partial = partial
        self.name = name
        self.options = options
        self.context = context
        self.page_template = page_template
        self.attrs = options.fixed

    def __call__(self) -> SafeString:
        """Resolve the wrapper attributes, then render the body before adding the close.

        A lookup that fails silently reads `string_if_invalid` off the bound template.
        """
        context, options, origin = self.context, self.options, self.partial.origin
        if context.template is None and (
            isinstance(options.poll, FilterExpression)
            or isinstance(options.close, FilterExpression)
        ):
            with context.bind_template(self._owner()):
                attrs = options.attrs_for(self.name, origin, context)
                close = options.close_for(self.name, origin, context)
        else:
            attrs = options.attrs_for(self.name, origin, context)
            close = options.close_for(self.name, origin, context)
        self.attrs = attrs
        body = self.partial.render(context, page_template=self.page_template)
        self.attrs = attrs + close
        return body

    def _owner(self) -> Template:
        """Return the template a read binds, the page one or the body standing in."""
        if self.page_template is None:
            return cast("Template", self.partial)
        return self.page_template


def render_zone_body(
    partial: "ZonePartial",
    name: str,
    options: ZoneOptions,
    context: "Context",
    *,
    page_template: Template | None = None,
    around: "Callable[[Callable[[], str]], str] | None" = None,
    stashed: bool = False,
) -> tuple[SafeString, SafeString]:
    """Render one zone body and its addressable wrapper element.

    Returned separately since append/prepend graft the bare body, morph the wrapper.
    An `around` call renders the body, as the page boundaries enclosing the zone do.
    """
    if options.reload == LOADING:
        return _render_loading_body(
            partial, name, options, context, page_template, around, stashed=stashed
        )
    render = _BodyRender(partial, name, options, context, page_template)
    body = render() if around is None else SafeString(around(render))
    return body, _wrap_zone(options.tag, name, body, extra=render.attrs)


def _render_loading_body(
    partial: "ZonePartial",
    name: str,
    options: ZoneOptions,
    context: "Context",
    page_template: Template | None,
    around: "Callable[[Callable[[], str]], str] | None",
    *,
    stashed: bool,
) -> tuple[SafeString, SafeString]:
    """Render a zone reloading to its loading UI, the inline boundary stashes inside.

    A `stashed` zone carries its own skeleton in its wrapper, which only a morph places.
    """
    render = _BodyRender(partial, name, options, context, page_template)
    with stashing():
        body = render() if around is None else SafeString(around(render))
    require_bundle(context, RELOAD_CHUNK_KEY)
    inner = body + _skeleton_stash(name, context) if stashed else body
    return body, _wrap_zone(options.tag, name, inner, extra=render.attrs)


def _skeleton_stash(name: str, context: "Context") -> str:
    """Return the `loading.<zone>.djx` stash of `name`, once per zone and response."""
    seen = cast("dict[object, bool]", context.render_context.dicts[0])
    slot = (_STASHED, name)
    path = context.get(TEMPLATE_PATH_KEY)
    if slot in seen or not isinstance(path, str | Path):
        return ""
    skeleton = zone_skeleton(Path(path), name)
    if skeleton is None:
        return ""
    seen[slot] = True
    return stash_markup(name, render_skeleton(skeleton, context))


def render_zone_standalone(
    partial: "ZonePartial", name: str, options: ZoneOptions, context: "Context"
) -> SafeString:
    """Render one zone body wrapped in its addressable element."""
    _body, wrapped = render_zone_body(partial, name, options, context)
    return wrapped


class ZonePartial:
    """Standalone renderable for one zone body, shared by every thread rendering it.

    It keeps no per-render state, so a render's page template rides the render context.
    """

    def __init__(
        self, nodelist: NodeList, name: str, origin: "Origin | None", engine: Engine
    ) -> None:
        """Store the body node list and the template identity it stands for."""
        self.nodelist = nodelist
        self.name = name
        self.origin = origin
        self.engine = engine

    def render(
        self, context: "Context", *, page_template: Template | None = None
    ) -> SafeString:
        """Render the zone body inside its own template state.

        The page template, bound or passed, answers DEBUG for nested zones as well.
        """
        if isinstance(context.template, Template):
            page_template = context.template
        as_template = cast("Template", self)
        owner = as_template if page_template is None else page_template
        with context.render_context.push_state(owner):
            if context.template is None:
                with context.bind_template(owner):
                    context.template_name = self.name
                    return self.nodelist.render(context)
            return self.nodelist.render(context)

    def get_exception_info(
        self, _exception: Exception, _token: "Token"
    ) -> dict[str, object]:
        """Return no debug info, as a render without a page template has no source."""
        return {}


class ZoneNode(Node):
    """A named zone of a page template, always rendered inline."""

    child_nodelists = ("nodelist",)

    def __init__(
        self, name: str, partial: ZonePartial, *, options: ZoneOptions
    ) -> None:
        """Store the zone name, its body partial, and its rendering options."""
        self.name = name
        self.partial = partial
        self.nodelist = partial.nodelist
        self.options = options

    @override
    def render(self, context: "Context") -> SafeString:
        """Render the zone inline, its reload skeleton stashed after it once.

        Under the client router the zone sits between enclosing comments.
        """
        wrapped = render_zone_standalone(self.partial, self.name, self.options, context)
        if self.options.reload == LOADING:
            wrapped = SafeString(wrapped + _skeleton_stash(self.name, context))
        response_id = request_response_id(context.get(REQUEST_KEY))
        if response_id is None:
            return wrapped
        return SafeString(enclosed(ZONE, response_id, wrapped))


def zone_reads(node: Node, _reading: Reading) -> Reads:
    """Return what a zone reads beside its body, the names of its wrapper options."""
    return Reads(cast("ZoneNode", node).options.reads)


type Ancestor = type[Node] | tuple[type[Node], ...]
"""A node class, or several, whose subtree a walk tells apart."""


def _zones_inside(
    nodelist: NodeList, ancestor: "Ancestor", *, inside: bool
) -> "Iterator[str]":
    """Yield the zone names of `nodelist`, all of them once `inside` an `ancestor`."""
    for node in nodelist:
        if inside and isinstance(node, ZoneNode):
            yield node.name
        now_inside = inside or isinstance(node, ancestor)
        for child in child_nodelists(node):
            yield from _zones_inside(child, ancestor, inside=now_inside)


def zones_under(nodelist: NodeList, ancestor: "Ancestor") -> "Iterator[str]":
    """Yield the name of every zone below an `ancestor` node, zone bodies included."""
    return _zones_inside(nodelist, ancestor, inside=False)


def _parse_options(parser: "Parser", token: "Token") -> tuple[str, ZoneOptions]:
    """Return the zone name and its parsed rendering options."""
    bits = token.split_contents()
    if len(bits) < _ZONE_NAME_INDEX + 1:
        msg = '{% zone %} tag requires a quoted zone name, e.g. {% zone "name" %}.'
        raise TemplateSyntaxError(msg)
    name = _literal(bits[_ZONE_NAME_INDEX], "name")
    if SLUG.fullmatch(name) is None:
        msg = (
            "{% zone %} name must be an ASCII slug of letters, digits, - and _, "
            f"got {name!r}."
        )
        raise TemplateSyntaxError(msg)
    values: dict[str, str] = {}
    html: dict[str, str] = {}
    poll: int | FilterExpression | None = None
    close: str | float | FilterExpression | None = None
    for part in bits[_ZONE_NAME_INDEX + 1 :]:
        key, sep, raw = part.partition("=")
        if not sep:
            msg = (
                f"{{% zone %}} option {part!r} is missing '='. Write options "
                'as key="value" with no spaces around =.'
            )
            raise TemplateSyntaxError(msg)
        if key == _POLL_KWARG:
            poll = _poll_option(parser, raw)
        elif key == _CLOSE_KWARG:
            close = _close_option(parser, raw)
        elif key in _KWARGS:
            values[key] = _literal(raw, f"{key}=")
        else:
            html[_attribute_name(key)] = _attribute_value(key, raw)
    reload = _validate_reload(values.get(_RELOAD_KWARG, KEEP))
    delay = None
    if _DELAY_KWARG in values:
        if reload != LOADING:
            msg = f'{{% zone %}} delay= applies to reload="{LOADING}" only.'
            raise TemplateSyntaxError(msg)
        delay = _validate_delay(values[_DELAY_KWARG])
    options = ZoneOptions(
        tag=values.get(_TAG_KWARG) or _DEFAULT_TAG,
        poll=poll,
        close=close,
        reload=reload,
        delay=delay,
        html="".join(format_html(' {}="{}"', key, raw) for key, raw in html.items()),
    )
    return name, options


def _attribute_name(key: str) -> str:
    """Return `key` when it names an HTML global, `aria-*` or `data-*` attribute.

    The runtime owns the other `data-next-*` names, and an unknown one is a misspelling.
    """
    if key.startswith(_RESERVED_ATTR_PREFIX) and key not in _AUTHOR_ATTRS:
        msg = f"{{% zone %}} reserves the {key!r} attribute for the framework."
        raise TemplateSyntaxError(msg)
    if key in _GLOBAL_ATTRS or _PREFIXED_ATTR.fullmatch(key):
        return key
    msg = (
        f"{{% zone %}} got an unknown option {key!r}. The valid options are tag, "
        "poll, close, reload, and delay, plus the HTML global, aria-* and data-* "
        "attributes of the wrapper."
    )
    raise TemplateSyntaxError(msg)


def _attribute_value(key: str, raw: str) -> str:
    """Return the literal value of a wrapper attribute, reserve accepting off alone."""
    value = _literal(raw, f"{key}=")
    if key == RESERVE_ATTR and value != _OFF:
        msg = f"{{% zone %}} {RESERVE_ATTR} must be {_OFF}, got {value!r}."
        raise TemplateSyntaxError(msg)
    return value


def _validate_reload(value: str) -> str:
    """Return a validated reload mode or raise on an unknown value."""
    if value not in _RELOADS:
        modes = ", ".join(_RELOADS)
        msg = f"{{% zone %}} reload must be one of {modes}, got {value!r}."
        raise TemplateSyntaxError(msg)
    return value


def _validate_delay(value: str) -> int | None:
    """Return the delay in ms, `None` for the default one, from a duration literal."""
    try:
        seconds = parse_duration(value)
    except DurationError as error:
        msg = f"{{% zone %}} delay= refuses its value, {error}."
        raise TemplateSyntaxError(msg) from error
    ms = round(seconds * _MS_PER_SECOND)
    return None if ms == DEFAULT_DELAY_MS else ms


def _poll_option(parser: "Parser", raw: str) -> int | FilterExpression:
    """Return a constant poll interval in ms, or the expression each render resolves.

    Django reads an unquoted number as its literal and an unquoted `5s` as a lookup.
    """
    expression = parser.compile_filter(raw)
    value = expression.var
    if isinstance(value, Variable):
        if value.lookups is not None:
            if value.lookups[0][:1].isdigit():
                msg = f'{{% zone %}} poll= takes a quoted duration as "5s", got {raw}.'
                raise TemplateSyntaxError(msg)
            return expression
        value = value.literal
    if expression.filters:
        return expression
    try:
        return _poll_ms(value)
    except DurationError as error:
        msg = f"{{% zone %}} poll= refuses its value, {error}."
        raise TemplateSyntaxError(msg) from error


def _close_option(parser: "Parser", raw: str) -> str | float | FilterExpression | None:
    """Return a constant close result, or the expression each render resolves."""
    expression = parser.compile_filter(raw)
    value = expression.var
    if expression.filters or (isinstance(value, Variable) and value.lookups):
        return expression
    constant: str | float | None = (
        value.literal if isinstance(value, Variable) else value
    )
    return constant


@register.tag(name="zone")
def do_zone(parser: "Parser", token: "Token") -> ZoneNode:
    """Compile `{% zone "name" tag=... poll=... close=... reload=... %}` and its body.

    Registers nothing with the zone registry, derived from the compiled page template.
    """
    name, options = _parse_options(parser, token)
    body = parser.parse(_END_ZONE)
    parser.delete_first_token()
    partial = ZonePartial(
        nodelist=body, name=name, origin=parser.origin, engine=djx.engine()
    )
    return ZoneNode(name=name, partial=partial, options=options)


__all__ = [
    "CLOSE_ATTR",
    "DEFAULT_DELAY_MS",
    "DELAY_ATTR",
    "KEEP",
    "LOADING",
    "MAX_POLL_MS",
    "MIN_POLL_MS",
    "POLL_ATTR",
    "RELOAD_ATTR",
    "ZONE_ATTR",
    "Ancestor",
    "ZoneNode",
    "ZoneOptions",
    "ZonePartial",
    "do_zone",
    "register",
    "render_zone_body",
    "render_zone_standalone",
    "zone_reads",
    "zones_under",
]
