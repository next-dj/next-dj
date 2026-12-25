"""The context names a template reads, from the reads each node class declares."""

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast, override

from django.template import Template, TemplateDoesNotExist, TemplateSyntaxError
from django.template.base import (
    UNKNOWN_SOURCE,
    FilterExpression,
    Node,
    NodeList,
    TextNode,
    TokenType,
    Variable,
    VariableNode,
)
from django.template.defaulttags import (
    AutoEscapeControlNode,
    CommentNode,
    CsrfTokenNode,
    CycleNode,
    FilterNode,
    FirstOfNode,
    ForNode,
    IfChangedNode,
    IfNode,
    LoadNode,
    LoremNode,
    NowNode,
    RegroupNode,
    ResetCycleNode,
    SpacelessNode,
    TemplateTagNode,
    URLNode,
    VerbatimNode,
    WidthRatioNode,
    WithNode,
    querystring,
)
from django.template.library import (
    InclusionNode,
    SimpleBlockNode,
    SimpleNode,
    TagHelperNode,
)
from django.template.loader_tags import IncludeNode
from django.template.smartif import TokenBase
from django.templatetags.cache import CacheNode
from django.templatetags.i18n import (
    BlockTranslateNode,
    GetAvailableLanguagesNode,
    GetCurrentLanguageBidiNode,
    GetCurrentLanguageNode,
    GetLanguageInfoListNode,
    GetLanguageInfoNode,
    LanguageNode,
    TranslateNode,
)
from django.templatetags.l10n import LocalizeNode
from django.templatetags.static import PrefixNode, StaticNode
from django.templatetags.tz import GetCurrentTimezoneNode, LocalTimeNode, TimezoneNode

from next import djx
from next.caches import Registry
from next.interpolation import Interpolation
from next.seeding import CSRF_KEY
from next.utils import child_nodelists


if TYPE_CHECKING:
    from next.components.manager import ComponentsManager


_BINDING_ATTRS: Final = frozenset(
    {"asvar", "target_var", "var_name", "variable", "variable_name", "varname"}
)
_FILTERED: Final = frozenset({"var"})
"""The name `{% filter %}` pushes its body under, which its own expression reads."""
_OPERANDS: Final = ("first", "second", "value")
_LOOP: Final = "forloop"
_BLOCK: Final = "block"
_CSRF: Final = frozenset({CSRF_KEY})
_BUILTINS: Final = frozenset({"True", "False", "None"})
"""The names every Django context answers before any dict of the render."""


def _root(value: object) -> str | None:
    if isinstance(value, FilterExpression):
        value = value.var
    if isinstance(value, Variable) and value.lookups:
        return str(value.lookups[0])
    return None


def _names(value: object) -> Iterator[str]:
    """Yield the first lookup of every variable a value of a node reads."""
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, Node | NodeList | str):
            continue
        if isinstance(item, Interpolation):
            pending.extend(item.parts)
        elif isinstance(item, FilterExpression | Variable):
            root = _root(item)
            if root is not None:
                yield root
            if isinstance(item, FilterExpression):
                pending.extend(arg for _func, args in item.filters for _l, arg in args)
        elif isinstance(item, TokenBase):
            pending.extend(getattr(item, name, None) for name in _OPERANDS)
        elif isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, list | tuple):
            pending.extend(item)


def read_names(value: object) -> frozenset[str]:
    """Return the first lookup of every variable `value` reads, a filter's included.

    `True`, `False` and `None` are no read, as every Django context answers them.
    """
    return frozenset(_names(value)) - _BUILTINS


def _own(node: Node) -> Iterator[object]:
    """Yield every value `node` holds outside its child node lists."""
    lists = set(node.child_nodelists)
    for name, value in vars(node).items():
        if name not in lists and name not in {"token", "origin"}:
            yield value


def _bound(node: Node) -> Iterator[str]:
    """Yield the names a tag assigns with `as name`, visible from then on."""
    for name in _BINDING_ATTRS:
        value = getattr(node, name, None)
        if isinstance(value, str) and value:
            yield value


def _inner(node: Node, scope: frozenset[str]) -> frozenset[str]:
    """Return the names the child node lists of `node` see bound."""
    if isinstance(node, ForNode):
        return scope | {*node.loopvars, _LOOP}
    if isinstance(node, WithNode):
        return scope | {str(key) for key in node.extra_context}
    return scope


def reads(nodelist: NodeList) -> tuple[frozenset[str], frozenset[str]]:
    """Return the names a template reads unbound and the names its tags assign."""
    read: set[str] = set()
    assigned: set[str] = set()
    pending: list[tuple[NodeList, frozenset[str]]] = [(nodelist, frozenset())]
    while pending:
        nodes, scope = pending.pop()
        for node in nodes:
            assigned.update(_bound(node))
            for value in _own(node):
                read.update(name for name in _names(value) if name not in scope)
            inner = _inner(node, scope)
            pending.extend((child, inner) for child in child_nodelists(node))
    return frozenset(read), frozenset(assigned)


@dataclass(frozen=True, slots=True)
class Reads:
    """The context names a template reads, with the nodes that declared no reads.

    One such node may read any name, so a read holding one reads them all. `inner`
    names what a node binds for its own child node lists.
    """

    names: frozenset[str] = frozenset()
    opaque: frozenset[str] = frozenset()
    inner: frozenset[str] = frozenset()

    @property
    def every(self) -> bool:
        """Return whether a node of the template may read any name."""
        return bool(self.opaque)

    def __or__(self, other: "Reads") -> "Reads":
        """Return what this read and `other` read together."""
        return Reads(
            self.names | other.names,
            self.opaque | other.opaque,
            self.inner | other.inner,
        )


NOTHING: Final = Reads()
"""The read of a node that reads no name of the context."""

type NodeReader = Callable[[Node, Reading], Reads]
"""What a node of one class reads, its child node lists left to the walk."""

type ReadsKey = type[Node] | Callable[..., object]
"""A node class, or the function a simple or inclusion tag compiles from."""


def node_label(node: Node) -> str:
    """Return the dotted name of the class of `node`, which a warning names."""
    kind = type(node)
    return f"{kind.__module__}.{kind.__qualname__}"


def opaque(node: Node) -> Reads:
    """Return the read of a node that may read any name."""
    return Reads(opaque=frozenset({node_label(node)}))


def own_reads(node: Node, _reading: "Reading | None" = None) -> Reads:
    """Return the names the values of `node` read, its child node lists left out."""
    return Reads(frozenset(_names(tuple(_own(node)))) - _BUILTINS)


def _nothing(_node: Node, _reading: "Reading") -> Reads:
    return NOTHING


def _filtered(node: Node, reading: "Reading") -> Reads:
    """Return the read of `{% filter %}`, whose expression reads the body it pushes."""
    found = own_reads(node, reading)
    return Reads(found.names - _FILTERED)


def _csrf(_node: Node, _reading: "Reading") -> Reads:
    return Reads(_CSRF)


def _variable(node: Node, reading: "Reading") -> Reads:
    """Return the read of `{{ value }}`, any name for `{{ block.super }}`.

    The parent block it renders holds reads of its own, outside the walked node list.
    """
    if _root(cast("VariableNode", node).filter_expression) == _BLOCK:
        return opaque(node)
    return own_reads(node, reading)


def _helper(node: Node, reading: "Reading") -> Reads:
    """Return the read of a simple or inclusion tag, any name for one taking context.

    An inclusion tag renders in a context of its own, which takes `csrf_token` along.
    """
    helper = cast("TagHelperNode", node)
    if helper.takes_context:
        return opaque(node)
    found = own_reads(node, reading)
    if isinstance(node, SimpleBlockNode):
        found |= reading.nodelist(node.nodelist)
    if isinstance(node, InclusionNode):
        found |= Reads(_CSRF)
    return found


def _include(node: Node, reading: "Reading") -> Reads:
    """Return the read of `{% include %}`, any name for a name only a render knows.

    An `only` include reads its own arguments alone.
    """
    include = cast("IncludeNode", node)
    found = own_reads(node, reading)
    if include.isolated_context:
        return found
    expression = include.template
    name = expression.var
    if expression.filters or not isinstance(name, str):
        return found | opaque(node)
    try:
        template = djx.engine().get_template(name)
    except (TemplateDoesNotExist, TemplateSyntaxError):
        return found | opaque(node)
    inner = reading.template(template)
    passed = frozenset(include.extra_context)
    return found | Reads(inner.names - passed, inner.opaque)


def _translated(node: Node, reading: "Reading") -> Reads:
    """Return the read of `{% blocktranslate %}`, the variables of its text included."""
    block = cast("BlockTranslateNode", node)
    tokens = (*block.singular, *(block.plural or ()))
    named = frozenset(
        token.contents for token in tokens if token.token_type is TokenType.VAR
    )
    bound = frozenset(block.extra_context) | {block.countervar or ""}
    found = own_reads(node, reading)
    return found | Reads(named - bound)


_DJANGO: Final[Mapping[type[Node], NodeReader]] = {
    TextNode: _nothing,
    CommentNode: _nothing,
    LoadNode: _nothing,
    ResetCycleNode: _nothing,
    VerbatimNode: _nothing,
    TemplateTagNode: _nothing,
    CsrfTokenNode: _csrf,
    VariableNode: _variable,
    IncludeNode: _include,
    SimpleNode: _helper,
    SimpleBlockNode: _helper,
    InclusionNode: _helper,
    BlockTranslateNode: _translated,
    AutoEscapeControlNode: own_reads,
    CacheNode: own_reads,
    CycleNode: own_reads,
    FilterNode: _filtered,
    FirstOfNode: own_reads,
    ForNode: own_reads,
    GetAvailableLanguagesNode: own_reads,
    GetCurrentLanguageBidiNode: own_reads,
    GetCurrentLanguageNode: own_reads,
    GetCurrentTimezoneNode: own_reads,
    GetLanguageInfoListNode: own_reads,
    GetLanguageInfoNode: own_reads,
    IfChangedNode: own_reads,
    IfNode: own_reads,
    LanguageNode: own_reads,
    LocalTimeNode: own_reads,
    LocalizeNode: own_reads,
    LoremNode: own_reads,
    NowNode: own_reads,
    PrefixNode: own_reads,
    RegroupNode: own_reads,
    SpacelessNode: own_reads,
    StaticNode: own_reads,
    TimezoneNode: own_reads,
    TranslateNode: own_reads,
    URLNode: own_reads,
    WidthRatioNode: own_reads,
    WithNode: own_reads,
}
"""The built-in Django nodes, each matched by its exact class.

A subclass may read the context in its own `render`, so it declares its reads itself.
"""


_DJANGO_TAGS: Final[Mapping[Callable[..., object], NodeReader]] = {
    querystring: own_reads
}
"""The built-in simple tags reading no name through the context they take.

`{% querystring %}` reads the request off the context itself, which every render holds.
"""


class NodeReadsRegistry(Registry):
    """The reads each node class declares, over the built-in Django ones.

    A registered class answers for its subclasses too, and a tag function for its tag.
    """

    def __init__(self) -> None:
        """Start with no declaration beyond the built-in Django nodes."""
        super().__init__()
        self._readers: dict[ReadsKey, NodeReader] = {}

    def register(self, key: ReadsKey, reader: NodeReader) -> None:
        """Declare what a node of `key` reads, replacing any earlier declaration."""
        self._readers = {**self._readers, key: reader}
        self.changed()

    def reader(self, node: Node) -> NodeReader | None:
        """Return the declared reads of `node`, `None` for a node that declares none."""
        readers = self._readers
        if isinstance(node, TagHelperNode):
            declared = readers.get(node.func) or _DJANGO_TAGS.get(node.func)
            if declared is not None:
                return declared
        for kind in type(node).__mro__:
            declared = readers.get(kind)
            if declared is not None:
                return declared
        return _DJANGO.get(type(node))

    @override
    def clear(self) -> None:
        """Drop every declaration, the built-in Django nodes staying."""
        self._readers = {}


node_reads = NodeReadsRegistry()


def register_node_reads(key: ReadsKey, reader: NodeReader) -> None:
    """Declare what a node of class `key`, or of the tag function `key`, reads."""
    node_reads.register(key, reader)


def _scopes(
    node: Node, scope: frozenset[str], bound: frozenset[str]
) -> Iterator[tuple[NodeList, frozenset[str]]]:
    """Yield each child node list of `node` with the names bound inside it.

    The empty branch of a loop sees none of the loop names, nor the `bound` ones.
    """
    inner = _inner(node, scope) | bound
    empty = node.nodelist_empty if isinstance(node, ForNode) else None
    for child in _branches(node):
        yield child, scope if child is empty else inner


def _branches(node: Node) -> Iterator[NodeList]:
    """Yield the child node lists of `node`, each branch of an `{% if %}` apart.

    An `{% if %}` joins its branches in `nodelist`, yet one binds no name for another.
    """
    if isinstance(node, IfNode):
        for _condition, nodelist in node.conditions_nodelists:
            yield nodelist
    else:
        yield from child_nodelists(node)


type _Key = tuple[Path | None, object]
"""A template walked from one template path, a file by its name, any other by id."""


@dataclass(slots=True)
class Walk:
    """What the reads of one batch share, whichever template path they start from.

    `held` keeps the reads of each finished template, `partial` the templates whose
    walk met one of their callers again, and `files` every source file it read. A call
    resolves over `components`, by default the live ones, which a check runs ahead of.
    """

    held: dict[_Key, Reads] = field(default_factory=dict)
    stack: list[_Key] = field(default_factory=list)
    partial: set[_Key] = field(default_factory=set)
    files: set[Path] = field(default_factory=set)
    components: "ComponentsManager | None" = None


class Reading:
    """One read of a node list and the templates it reaches.

    `path` is the template path a component call resolves its name from, and `page`
    the `page.py` whose metadata a head tag folds.
    """

    __slots__ = ("page", "path", "walk")

    def __init__(
        self,
        path: Path | None = None,
        page: Path | None = None,
        walk: Walk | None = None,
    ) -> None:
        """Start a read, sharing `walk` with the read it branches from."""
        self.path = path
        self.page = page
        self.walk = Walk() if walk is None else walk

    def at(self, path: Path | None) -> "Reading":
        """Return the read of a template rendering from `path`, its walk shared."""
        return Reading(path, self.page, self.walk)

    def own(self, node: Node) -> Reads:
        """Return what `node` reads itself, its child node lists left out."""
        reader = node_reads.reader(node)
        return opaque(node) if reader is None else reader(node, self)

    def nodelist(self, nodelist: NodeList) -> Reads:
        """Return what `nodelist` reads, a name its own tags bind left out.

        A name a tag binds with `as` reads as bound for the nodes after it.
        """
        names: set[str] = set()
        found: set[str] = set()
        pending: list[tuple[NodeList, frozenset[str]]] = [(nodelist, frozenset())]
        while pending:
            nodes, scope = pending.pop()
            for node in nodes:
                read = self.own(node)
                names.update(read.names - scope)
                found.update(read.opaque)
                pending.extend(_scopes(node, scope, read.inner))
                scope |= frozenset(_bound(node))
        return Reads(frozenset(names), frozenset(found))

    def template(self, template: Template) -> Reads:
        """Return what `template` reads unbound, each call site subtracting its scope.

        A template met again inside its own walk reads nothing more there, and a file
        counts by its name, as a loader without a cache compiles it anew.
        """
        name = template.origin.name
        walk = self.walk
        key: _Key = (self.path, id(template) if name == UNKNOWN_SOURCE else name)
        held = walk.held.get(key)
        if held is not None:
            return held
        if key in walk.stack:
            walk.partial.update(walk.stack[walk.stack.index(key) + 1 :])
            return NOTHING
        if name != UNKNOWN_SOURCE:
            walk.files.add(Path(name))
        walk.stack.append(key)
        try:
            found = self.nodelist(template.nodelist)
        finally:
            walk.stack.pop()
        if key in walk.partial:
            walk.partial.discard(key)
        else:
            walk.held[key] = found
        return found


__all__ = [
    "NOTHING",
    "NodeReader",
    "NodeReadsRegistry",
    "Reading",
    "Reads",
    "ReadsKey",
    "Walk",
    "node_label",
    "node_reads",
    "opaque",
    "own_reads",
    "read_names",
    "reads",
    "register_node_reads",
]
