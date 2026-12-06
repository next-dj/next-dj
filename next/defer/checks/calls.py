"""The checks of client-trip component calls and of components that declare props."""

import inspect
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final, cast

from django.core.checks import CheckMessage, Tags
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError
from django.http import HttpRequest
from django.template import Engine, Template, TemplateSyntaxError
from django.template.base import Node, NodeList, TextNode
from django.template.defaulttags import ForNode, IfNode, WithNode

from next.boundaries.options import DeferMode
from next.checks import NEXT, register
from next.checks.common import RunMemo, get_route_manager, iter_scanned_pages
from next.components.context import component
from next.components.defer import defer_declarations
from next.components.info import BoundaryFiles, ComponentInfo
from next.components.reads import read_names, reads
from next.components.sources import get_components_manager
from next.components.tags import ComponentNode
from next.components.trip import addressable, client_mode, declared_props, prop_types
from next.conf import next_framework_settings
from next.defer.codes import (
    E_DEFER_ACCESS_OBJECT_NOT_PROP,
    E_DEFER_CALL_PASSES_NON_PROPS,
    E_DEFER_PROP_TOKEN_UNMINTABLE,
    W_DEFER_RELOAD_READS_UNDECLARED,
    W_DEFER_SNAPSHOT_WITHOUT_TRIP,
    W_DEFER_UNGUARDED_RELOAD,
)
from next.defer.errors import BoundaryPropsError
from next.defer.tokens.props import check_annotation, encode_props
from next.deps.introspect import cached_signature, cached_type_hints, prepared_parameter
from next.deps.providers import ParameterProvider
from next.deps.resolver import current_resolver
from next.discovery import iter_scanned_intercepts
from next.pages.checks.composed import iter_composed_pages
from next.pages.context import ContextByNameProvider
from next.pages.processors import context_processors
from next.permissions.access import declared
from next.permissions.nodes import HasPermNode
from next.urls.routes import page_route
from next.utils import child_nodelists


_GIVEN: Final = frozenset(
    {"request", "csrf_token", "children", "True", "False", "None"}
)
_GIVEN_PREFIXES: Final = ("_", "slot_", "current_")
_VISITOR: Final = frozenset({"user", "request", "perms"})
"""The names a template reads the visitor through, whom a loop over them follows."""
_PROCESSOR_FAILURES: Final = (
    AttributeError,
    DatabaseError,
    ImproperlyConfigured,
    LookupError,
    TypeError,
    ValueError,
)


@dataclass(frozen=True, slots=True)
class _Sources:
    """The components of one check run and the compiled template of each that has one.

    A template that fails to read or compile is left out, its own check names it.
    """

    components: tuple[ComponentInfo, ...]
    templates: dict[Path, Template]


_sources: RunMemo[_Sources] = RunMemo()
_NO_SOURCES: Final = _Sources((), {})


@dataclass(frozen=True, slots=True)
class TemplateCall:
    """One component call of a template, the component it resolves to and its mode."""

    node: ComponentNode
    info: ComponentInfo
    mode: DeferMode | None
    where: Path
    guarded: bool


def _walk(
    nodelist: NodeList, ancestors: tuple[Node, ...] = ()
) -> Iterator[tuple[Node, tuple[Node, ...]]]:
    for node in nodelist:
        yield node, ancestors
        for child in child_nodelists(node):
            yield from _walk(child, (*ancestors, node))


def _ruled(info: ComponentInfo | None) -> bool:
    """Whether `info` declares an access rule of its own."""
    if info is None or info.module_path is None:
        return False
    return bool(declared(info.module_path).requirements)


def _mode(node: ComponentNode, info: ComponentInfo) -> DeferMode | None:
    """Return the mode a call runs under, the call site over the module."""
    written = node.options
    if written is not None and written.mode is not None:
        return written.mode
    options = defer_declarations.options(info.module_path)
    return None if options is None else options.mode


def _rechecked(node: HasPermNode, call: ComponentNode) -> bool:
    """Whether a reload checks `node` again, a literal model permission over `call`."""
    granted = node.nodelist_true.get_nodes_by_type(ComponentNode)
    return (
        node.obj is None
        and node.literal_perm() is not None
        and any(held is call for held in granted)
    )


def _hides(node: Node, call: ComponentNode, anchor: Path) -> bool:
    """Whether `node` decides what the visitor sees of `call` where no reload can."""
    if isinstance(node, IfNode):
        return True
    if isinstance(node, HasPermNode):
        return not _rechecked(node, call)
    if isinstance(node, ComponentNode):
        return _ruled(get_components_manager().get_component(node.name, anchor))
    return False


def _follows_visitor(ancestors: tuple[Node, ...]) -> bool:
    """Whether a `{% for %}` around a call loops over what the visitor reaches.

    A name a `{% with %}` or a loop binds from the visitor counts as the visitor too.
    """
    visitor = set(_VISITOR)
    for node in ancestors:
        if isinstance(node, WithNode):
            visitor.update(
                str(name)
                for name, value in node.extra_context.items()
                if read_names(value) & visitor
            )
        elif isinstance(node, ForNode) and read_names(node.sequence) & visitor:
            return True
    return False


def _calls(template: Template, anchor: Path) -> Iterator[TemplateCall]:
    """Yield every component call of `template` that resolves from `anchor`."""
    for node, ancestors in _walk(template.nodelist):
        if not isinstance(node, ComponentNode):
            continue
        info = get_components_manager().get_component(node.name, anchor)
        if info is None:
            continue
        guarded = _follows_visitor(ancestors) or any(
            _hides(ancestor, node, anchor) for ancestor in ancestors
        )
        yield TemplateCall(node, info, _mode(node, info), anchor, guarded)


def _compiled(infos: tuple[ComponentInfo, ...]) -> dict[Path, Template]:
    """Return the compiled template of every component, skipping one that fails."""
    templates: dict[Path, Template] = {}
    for info in infos:
        path = info.template_path
        if path is None or path in templates:
            continue
        try:
            templates[path] = Template(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, TemplateSyntaxError):
            continue
    return templates


def _collect() -> _Sources:
    """Import every `component.py` of the listed backends and compile each template."""
    infos: list[ComponentInfo] = []
    for backend in get_components_manager().backends:
        backend.import_component_modules()
        infos.extend(backend.iter_components())
    components = tuple(infos)
    return _Sources(components, _compiled(components))


def _read() -> _Sources:
    """Return the components and templates of this run, read once per run."""
    if not next_framework_settings.COMPONENT_BACKENDS:
        return _NO_SOURCES
    return _sources.get(get_components_manager(), _collect)


def _components() -> tuple[ComponentInfo, ...]:
    """Return every component of the listed backends, each `component.py` imported."""
    return _read().components


def deferred_components() -> Iterator[ComponentInfo]:
    """Yield every component that defers, by `component.defer` or a `loading.djx`."""
    for info in _components():
        files = info.files
        options = defer_declarations.options(info.module_path)
        if (files is not None and files.loading is not None) or (
            options is not None and options.mode is not None
        ):
            yield info


def _component_templates() -> Iterable[tuple[Path, Template]]:
    """Return the compiled template of every component, compiled once per run."""
    return _read().templates.items()


def client_calls() -> Iterator[TemplateCall]:
    """Yield every client-trip call of the page templates and component templates."""
    sources = (*_component_templates(), *iter_composed_pages())
    for anchor, template in sources:
        for call in _calls(template, anchor):
            if client_mode(call.mode):
                yield call


def _opening(site: str) -> str:
    """Return the site of a call as the start of a sentence."""
    return site[:1].upper() + site[1:]


def _significant(node: Node) -> bool:
    return not isinstance(node, TextNode) or bool(node.s.strip())


def _shape_error(call: TemplateCall) -> CheckMessage | None:
    """Return `next.defer.E004` for a call with undeclared props, children or slots."""
    node = call.node
    undeclared = sorted(node.prop_names - set(declared_props(call.info)))
    if undeclared:
        problem = f"passes the undeclared props {', '.join(undeclared)}"
    elif node.has_slots or any(map(_significant, node.nodelist)):
        problem = "gives it children or slots"
    else:
        return None
    return E_DEFER_CALL_PASSES_NON_PROPS.emit(
        f"{_opening(node.site)} {problem}, but the component loads on a later "
        "request from its declared props alone.",
        hint="Declare every prop with component.defer(mode, props=(...)) and pass no "
        "children or slots to a client-trip component.",
        obj=str(call.where),
    )


def _unnamed_object(info: ComponentInfo) -> str | None:
    """Return the `obj=` of the rule of `info` that names no declared prop."""
    if info.module_path is None:
        return None
    props = declared_props(info)
    for requirement in declared(info.module_path).requirements:
        obj = requirement.obj
        if obj is not None and (not isinstance(obj, str) or obj not in props):
            return obj if isinstance(obj, str) else obj._meta.label
    return None


def _object_error(info: ComponentInfo) -> CheckMessage | None:
    """Return `next.defer.E005` for a client-trip rule whose object is no prop."""
    obj = _unnamed_object(info)
    if obj is None:
        return None
    return E_DEFER_ACCESS_OBJECT_NOT_PROP.emit(
        f"Component {info.name!r} loads on a later request, and its access rule names "
        f"the object {obj!r}, which is no declared prop, so the shell cannot check it "
        "before it mints the token.",
        hint="Name a declared prop in permission_required(perm, obj=...), or declare "
        "the object as a prop.",
        obj=str(info.module_path),
    )


def _unguarded(call: TemplateCall) -> CheckMessage | None:
    """Return `next.defer.W004` for a guarded call of a component without a rule."""
    if not call.guarded or _ruled(call.info):
        return None
    return W_DEFER_UNGUARDED_RELOAD.emit(
        f"{_opening(call.node.site)} sits under an {{% if %}}, a {{% for %}} over what "
        "the visitor reaches, an object-scoped, variable or else-branch {% has_perm %} "
        "or a guarding component, and a reload by its token checks none of them, so a "
        "visitor who loses that access still loads the component until the token "
        f"expires after MAX_AGE, as {call.info.name!r} declares no access rule.",
        hint="Declare the access in its component.py with component.login_required() "
        "or component.permission_required(), or check it in a page @context(..., "
        "guard=True) callable instead of the template.",
        obj=str(call.where),
    )


def _declared(info: ComponentInfo) -> DeferMode | None:
    options = defer_declarations.options(info.module_path)
    return None if options is None else options.mode


def _declared_client(info: ComponentInfo) -> bool:
    return client_mode(_declared(info))


def mints_tokens() -> bool:
    """Whether a component declares a client-trip mode or props, or a call loads one."""
    if any(_declared_client(info) or declared_props(info) for info in _components()):
        return True
    return next(client_calls(), None) is not None


@register(Tags.templates, NEXT)
def check_client_calls(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report the calls the reload path cannot serve.

    It covers `next.defer.E004`, `next.defer.E005` and `next.defer.W004`.
    """
    messages: dict[tuple[str | None, str], CheckMessage] = {}
    infos: dict[tuple[str, Path | None], ComponentInfo] = {}
    for call in client_calls():
        infos[call.info.name, call.info.module_path] = call.info
        for message in (_shape_error(call), _unguarded(call)):
            if message is not None:
                messages[message.id, message.msg] = message
    for info in _components():
        if _declared_client(info):
            infos[info.name, info.module_path] = info
    for info in infos.values():
        message = _object_error(info)
        if message is not None:
            messages[message.id, message.msg] = message
    return list(messages.values())


def _unsnapped(info: ComponentInfo) -> bool:
    """Whether `info` declares `snapshot=False`."""
    options = defer_declarations.options(info.module_path)
    return options is not None and not options.snapshot


def _call_modes() -> dict[Path | None, list[DeferMode | None]]:
    """Return the mode each call of a page or component template resolves to."""
    modes: dict[Path | None, list[DeferMode | None]] = {}
    for anchor, template in (*_component_templates(), *iter_composed_pages()):
        for call in _calls(template, anchor):
            modes.setdefault(call.info.module_path, []).append(call.mode)
    return modes


@register(Tags.templates, NEXT)
def check_snapshot_trips(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about a `snapshot=False` that holds no token (`next.defer.W017`).

    Only a client-trip boundary holds a token the router can fetch it with again.
    """
    unsnapped = [info for info in _components() if _unsnapped(info)]
    if not unsnapped:
        return []
    modes = _call_modes()
    return [
        W_DEFER_SNAPSHOT_WITHOUT_TRIP.emit(
            f"Component {info.name!r} declares snapshot=False, and no call of it "
            "loads it on a later request, so it holds no token a restored snapshot "
            "could fetch it with.",
            hint="Declare a load, visible or manual mode in component.defer() or at "
            "its call sites, or remove snapshot=False.",
            obj=str(info.module_path),
        )
        for info in unsnapped
        if not any(map(client_mode, modes.get(info.module_path) or [_declared(info)]))
    ]


def _token_calls() -> Iterator[TemplateCall]:
    """Yield every call of a component a token renders, by its mode or its props."""
    sources = (*_component_templates(), *iter_composed_pages())
    for anchor, template in sources:
        for call in _calls(template, anchor):
            if client_mode(call.mode) or addressable(call.info):
                yield call


def _annotation_errors(info: ComponentInfo) -> Iterator[CheckMessage]:
    """Yield `next.defer.E011` for each prop annotated with a type no token holds."""
    for name, annotation in prop_types(info).items():
        try:
            check_annotation(name, annotation)
        except BoundaryPropsError as exc:
            yield E_DEFER_PROP_TOKEN_UNMINTABLE.emit(
                f"Component {info.name!r} cannot mint its token, as {exc}",
                hint="Annotate the prop with a type the token codec carries.",
                obj=str(info.module_path),
            )


def _constant_error(call: TemplateCall) -> CheckMessage | None:
    """Return `next.defer.E011` for a constant prop of `call` that its token refuses."""
    names = frozenset(declared_props(call.info))
    constants = {
        name: value
        for name, value in call.node.constant_props().items()
        if name in names
    }
    try:
        encode_props(constants, prop_types(call.info), limit=sys.maxsize)
    except BoundaryPropsError as exc:
        return E_DEFER_PROP_TOKEN_UNMINTABLE.emit(
            f"{_opening(call.node.site)} cannot mint its token, as {exc}",
            hint="Pass a value of the type the prop is annotated with.",
            obj=str(call.where),
        )
    return None


@register(Tags.templates, NEXT)
def check_prop_types(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Refuse a declared prop no boundary token can carry (`next.defer.E011`).

    Its annotation is read once per component, a constant once per call site.
    """
    messages: dict[tuple[str | None, str], CheckMessage] = {}
    refused: set[Path | None] = set()
    for info in _components():
        for message in _annotation_errors(info):
            messages[message.id, message.msg] = message
            refused.add(info.module_path)
    for call in _token_calls():
        if call.info.module_path in refused:
            continue
        found = _constant_error(call)
        if found is not None:
            messages[found.id, found.msg] = found
    return list(messages.values())


def processor_names() -> frozenset[str] | None:
    """Return every name the context processors give, `None` when one cannot say."""
    names: set[str] = set()
    processors = (
        *Engine.get_default().template_context_processors,
        *context_processors(),
    )
    for processor in dict.fromkeys(processors):
        try:
            given = processor(HttpRequest())
        except _PROCESSOR_FAILURES:
            return None
        names.update(given)
    return frozenset(names)


def _context_keys(module_path: Path) -> frozenset[str] | None:
    """Return the keys the context functions of a module give, `None` for keyless."""
    keys: set[str] = set()
    for entry in component.get_functions(module_path):
        if entry.key is None:
            return None
        keys.add(entry.key)
    return frozenset(keys)


def _given(name: str) -> bool:
    return name in _GIVEN or name.startswith(_GIVEN_PREFIXES)


def _stray_reads(template: Template, known: frozenset[str]) -> list[str]:
    """Return the variables `template` reads that neither `known` nor itself binds."""
    read, assigned = reads(template.nodelist)
    return sorted(name for name in read - known - assigned if not _given(name))


def _stray(info: ComponentInfo, known: frozenset[str]) -> list[str]:
    """Return the variables the template of `info` reads that nothing gives it."""
    path = info.template_path
    template = None if path is None else _read().templates.get(path)
    return [] if template is None else _stray_reads(template, known)


def _error_stray(info: ComponentInfo, known: frozenset[str]) -> list[str]:
    """Return the variables the `error.djx` of `info` reads that a reload never gives.

    A reload renders it from the props and `error` alone, as no context function runs.
    """
    path = None if info.files is None else info.files.error
    if path is None:
        return []
    try:
        template = Template(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, TemplateSyntaxError):
        return []
    return _stray_reads(template, known | {"error"})


def _by_name(param: inspect.Parameter, providers: Iterable[ParameterProvider]) -> bool:
    """Whether a context key named after `param` is all a resolve fills it from."""
    named = False
    for provider in providers:
        verdict = provider.static_can_handle(param)
        if verdict is True:
            return False
        named = named or (
            verdict is None and isinstance(provider, ContextByNameProvider)
        )
    return named


def _unfed(info: ComponentInfo, known: frozenset[str]) -> list[str]:
    """Return the parameters a context function of `info` reads by a name none gives."""
    resolver = current_resolver()
    found: dict[str, None] = {}
    for entry in component.get_functions(cast("Path", info.module_path)):
        func = entry.func
        hints = cached_type_hints(func)
        for name, raw in cached_signature(func).parameters.items():
            if resolver.skips(raw) or raw.default is not raw.empty or name in known:
                continue
            param, _fallback = prepared_parameter(name, raw, hints)
            if _by_name(param, resolver.providers):
                found[name] = None
    return list(found)


def _captured() -> frozenset[str]:
    """Return every kwarg a page route captures, which a reload hands its component."""
    route_manager, _errors = get_route_manager()
    if route_manager is None:
        return frozenset()
    names: set[str] = set()
    for router in route_manager.backends:
        scanned = (*iter_scanned_pages(router), *iter_scanned_intercepts(router))
        for root, url_path, _page_path in scanned:
            route = page_route(root, url_path)
            if route is not None:
                names.update(route.kwargs)
    return frozenset(names)


def _unfed_warnings(
    info: ComponentInfo, processors: frozenset[str], captured: frozenset[str]
) -> list[CheckMessage]:
    """Return `next.defer.W003` for each name `info` reads that its props never give."""
    module = info.module_path
    keys = None if module is None else _context_keys(module)
    if keys is None:
        return []
    props = frozenset(declared_props(info))
    known = keys | processors | props
    found: list[CheckMessage] = []
    stray = _stray(info, known)
    if stray:
        found.append(
            W_DEFER_RELOAD_READS_UNDECLARED.emit(
                f"Component {info.name!r} declares its props, and its template reads "
                f"{', '.join(stray)}, which no declared prop, context function or "
                "context processor gives it, so a reload renders it empty.",
                hint="Declare it as a prop, compute it in a @component.context "
                "function, or bind it in the template.",
                obj=str(info.template_path),
            )
        )
    stray = _error_stray(info, processors | props)
    if stray:
        found.append(
            W_DEFER_RELOAD_READS_UNDECLARED.emit(
                f"Component {info.name!r} declares its props, and its error.djx reads "
                f"{', '.join(stray)}, which is no declared prop, so the error UI of a "
                "reload or a retry renders it empty.",
                hint="Declare it as a prop, or read only the props and error in the "
                "error.djx.",
                obj=str(cast("BoundaryFiles", info.files).error),
            )
        )
    unfed = _unfed(info, known | captured)
    if unfed:
        found.append(
            W_DEFER_RELOAD_READS_UNDECLARED.emit(
                f"Component {info.name!r} declares its props, and its context "
                f"functions take {', '.join(unfed)}, which no declared prop, context "
                "function, context processor or route kwarg gives them, so a reload "
                "resolves them without the call site.",
                hint="Add the name to component.defer(..., props=(...)) so the call "
                "passes it, or give the parameter a default.",
                obj=str(module),
            )
        )
    return found


@register(Tags.templates, NEXT)
def check_declared_props(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about a name a props-declaring component reads but is never given.

    A reload renders such a component from its declared props alone (`next.defer.W003`).
    """
    processors = processor_names()
    if processors is None:
        return []
    declaring = [info for info in _components() if declared_props(info)]
    if not declaring:
        return []
    captured = _captured()
    return [
        message
        for info in declaring
        for message in _unfed_warnings(info, processors, captured)
    ]


__all__ = [
    "TemplateCall",
    "check_client_calls",
    "check_declared_props",
    "check_prop_types",
    "check_snapshot_trips",
    "client_calls",
    "deferred_components",
    "mints_tokens",
    "processor_names",
]
