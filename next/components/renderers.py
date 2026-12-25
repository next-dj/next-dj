"""Component renderers and render-time helpers."""

from __future__ import annotations

import contextlib
import functools
import re
from collections.abc import MutableMapping
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Final, Protocol, cast, override

from django.http import HttpResponse
from django.template import Node, Origin, Template, TemplateSyntaxError

from next import djx
from next.caches import DEFAULT_CACHE_SIZE, LruCache, lock
from next.conf import fail_loudly
from next.deps import ResolutionContext, render_dep_cache
from next.deps.cache import DependencyCache, request_memo
from next.deps.resolver import current_resolver
from next.deps.runner import bridge
from next.introspect import callable_name
from next.marks import marked, rendered
from next.permissions.errors import UnknownAccessObjectError
from next.seeding import (
    ACTION_ANCHOR_KEY,
    COLLECTOR_KEY,
    COMPONENT_MODULE_PATH_KEY,
    CSRF_KEY,
    PAGE_MODULE_PATH_KEY,
    REQUEST_KEY,
    TEMPLATE_PATH_KEY,
    RenderContext,
    base_layer,
)
from next.stamps import fresh, snapshot
from next.utils import template_edits_watched

from .access import GRANTED, OPEN, AccessDecision, decide
from .boundaries import current_attempt
from .context import component
from .errors import (
    ComponentContextConflictError,
    ComponentContextCycleError,
    ComponentModuleImportError,
)
from .modules import component_load, last_load_error, load_component_module


if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

    from django.db.models import Model
    from django.http import HttpRequest

    from next.assets import AssetCollector
    from next.permissions.markers import AccessObject
    from next.serializers import JsonSerializer

    from .context import ContextFunction, ContextLookup
    from .info import ComponentInfo
    from .modules import Loaded


# Prop names published by the call site, so a keyless context cannot take them.
COMPONENT_PROPS_CONTEXT_KEY = "_component_props"

# Keys the render path owns, so overwriting one breaks the render itself.
_RESERVED_CONTEXT_KEYS = frozenset(
    {
        ACTION_ANCHOR_KEY,
        COLLECTOR_KEY,
        COMPONENT_MODULE_PATH_KEY,
        COMPONENT_PROPS_CONTEXT_KEY,
        CSRF_KEY,
        PAGE_MODULE_PATH_KEY,
        REQUEST_KEY,
        TEMPLATE_PATH_KEY,
        "children",
    }
)

SLOT_KEY_PREFIX = "slot_"


def _compiled_template(text: str, path: Path, *, passes: bool) -> Template:
    """Return `text` compiled as the template at `path`, which its nodes name."""
    return djx.Template(text, origin=Origin(str(path)), name=str(path), passes=passes)


class ComponentContext(RenderContext):
    """The template context of one component render, over the layers its caller reads.

    The caller's layers are shared, so a `cycle ... as` writes its own top layer.
    """

    def __init__(
        self,
        shared: Sequence[dict[str, Any]],
        own: dict[str, Any],
        request: HttpRequest | None,
    ) -> None:
        """Stack `own` over the `shared` layers, a base layer first, all in place."""
        super().__init__()
        self.request = request
        self.shared = tuple(shared)
        self.dicts = [*self.shared, own]

    @override
    def set_upward(self, key: int | str | Node, value: object) -> None:
        """Set `key` in the nearest own layer holding it, else in the top one."""
        target = self.dicts[-1]
        for layer in reversed(self.dicts):
            if key in layer:
                if not any(layer is held for held in self.shared):
                    target = layer
                break
        target[key] = value


class ComponentScope(MutableMapping[str, Any]):
    """The context one component render reads, its own keys over the call-site layers.

    The layers are read in place and every write lands in `own`, so nothing is copied.
    """

    __slots__ = ("layers", "own")

    def __init__(self, own: dict[str, Any], layers: Sequence[dict[str, Any]]) -> None:
        """Hold `own` above `layers`, the base layer first and the innermost last."""
        self.own = own
        self.layers = layers

    @override
    def __getitem__(self, key: str) -> Any:
        own = self.own
        if key in own:
            return own[key]
        for layer in reversed(self.layers):
            if key in layer:
                return layer[key]
        raise KeyError(key)

    @override
    def __contains__(self, key: object) -> bool:
        return key in self.own or any(key in layer for layer in self.layers)

    @override
    def __setitem__(self, key: str, value: Any) -> None:
        self.own[key] = value

    @override
    def __delitem__(self, key: str) -> None:
        del self.own[key]

    @override
    def __iter__(self) -> Iterator[str]:
        return iter(self.flat())

    @override
    def __len__(self) -> int:
        return len(self.flat())

    def flat(self) -> dict[str, Any]:
        """Return every key the scope reads as one fresh dict, `own` winning."""
        merged: dict[str, Any] = {}
        for layer in self.layers:
            merged.update(layer)
        merged.update(self.own)
        return merged

    def derived(self, request: HttpRequest | None) -> ComponentScope:
        """Return a scope over this one whose writes leave this one alone.

        A caller's base layer without the token of `request`, as Django's own, gets one.
        """
        layers = self.layers
        if request is not None and CSRF_KEY not in layers[0]:
            return ComponentScope({}, (base_layer(request), *layers[1:], self.own))
        return ComponentScope({}, (*layers, self.own))

    def context(self, request: HttpRequest | None) -> ComponentContext:
        """Return the template context of the scope, sharing every layer."""
        return ComponentContext(self.layers, self.own, request)


def _scoped(
    context_data: Mapping[str, Any], request: HttpRequest | None
) -> ComponentScope:
    """Return a scope a strategy writes into, the caller's mapping left alone."""
    if isinstance(context_data, ComponentScope):
        return context_data.derived(request)
    return ComponentScope(dict(context_data), (base_layer(request),))


@dataclass(frozen=True, slots=True)
class TemplateSource:
    """Template text together with the file it was read from."""

    text: str
    path: Path


class ComponentTemplateLoader:
    """Read template source from a `.djx` file or a `component` module string."""

    passes: ClassVar[bool] = False
    """Whether a compile runs the bound template passes, which only reuse repays."""

    def load_source(self, info: ComponentInfo) -> TemplateSource | None:
        """Return the template text for `info` with the file it came from.

        The one place that picks between the `.djx` body and the `component` string.
        """
        if info.template_path is not None and info.template_path.suffix == ".djx":
            with contextlib.suppress(OSError, UnicodeDecodeError):
                text = info.template_path.read_text(encoding="utf-8")
                return TemplateSource(text, info.template_path)

        if info.module_path is not None:
            module = load_component_module(info.module_path)
            module_text: str | None = getattr(module, "component", None)
            if module_text is not None:
                return TemplateSource(module_text, info.module_path)

        return None

    def load(self, info: ComponentInfo) -> str | None:
        """Return raw template text for `info` or `None` when unavailable."""
        source = self.load_source(info)
        return source.text if source is not None else None

    def load_template(self, info: ComponentInfo) -> Template | None:
        """Return the compiled template for `info` or `None` when unavailable."""
        source = self.load_source(info)
        if source is None:
            return None
        return _compiled_template(source.text, source.path, passes=self.passes)

    def load_file(self, path: Path) -> Template | None:
        """Return the template compiled from the file at `path`, `None` when unreadable.

        It reads the `error.djx` beside a component, which `ComponentInfo` names.
        """
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        return _compiled_template(text, path, passes=self.passes)

    def clear(self) -> None:
        """Do nothing, because this loader holds no compiled state."""


@dataclass(frozen=True, slots=True)
class _CompiledTemplate:
    """A compiled template with the file it came from and the stamp of that file.

    A file that does not compile holds no template and the message of its failure.
    """

    source_path: Path
    stamp: int
    template: Template | None
    failure: str = ""


# The template and module files that define one component.
type _SourceKey = tuple[Path | None, Path | None]


def _source_stamps(info: ComponentInfo) -> dict[Path, int]:
    """Stamp every file a load may read for `info`, before any of them is read.

    A stamp after the read would pair old text with a newer mtime and hide an edit.
    """
    stamps: dict[Path, int] = {}
    for candidate in (info.template_path, info.module_path):
        if candidate is None or candidate in stamps:
            continue
        stamp = snapshot(candidate)
        if stamp is not None:
            stamps[candidate] = stamp
    return stamps


class CachedComponentTemplateLoader(ComponentTemplateLoader):
    """Reuse a compiled template until the file it was read from changes.

    A render costs at most one `stat`, and a `component` string reloads with its module.
    """

    passes: ClassVar[bool] = True

    def __init__(self, maxsize: int = DEFAULT_CACHE_SIZE) -> None:
        """Start with an empty LRU cache of at most `maxsize` compiled templates."""
        self._compiled: LruCache[_SourceKey, _CompiledTemplate] = LruCache(maxsize)
        # Taken around the cache mutations alone, never around a read or a parse.
        self._lock = lock()

    @override
    def load_template(self, info: ComponentInfo) -> Template | None:
        """Return the compiled template for `info` from the cache or a fresh read.

        Keyed by the defining files and revalidated against the body file's mtime.
        """
        key = (info.template_path, info.module_path)
        entry = self._compiled.get(key)
        if entry is not None and self._is_fresh(entry):
            return entry.template
        return self._compile(key, info)

    @override
    def load_file(self, path: Path) -> Template | None:
        """Return the template compiled from `path`, reused until the file changes.

        A syntax error is kept as well, so a broken file is not parsed per failure.
        """
        key = (path, None)
        entry = self._compiled.get(key)
        if entry is not None and self._is_fresh(entry):
            if entry.template is None:
                raise TemplateSyntaxError(entry.failure)
            return entry.template
        stamp = snapshot(path)
        try:
            template = super().load_file(path)
        except TemplateSyntaxError as exc:
            if stamp is not None:
                self._store(key, _CompiledTemplate(path, stamp, None, str(exc)))
            raise
        if template is None or stamp is None:
            self._drop(key)
            return template
        self._store(key, _CompiledTemplate(path, stamp, template))
        return template

    @override
    def clear(self) -> None:
        """Drop every compiled template."""
        with self._lock:
            self._compiled.clear()

    def _is_fresh(self, entry: _CompiledTemplate) -> bool:
        return not template_edits_watched() or fresh(entry.stamp, entry.source_path)

    def _compile(self, key: _SourceKey, info: ComponentInfo) -> Template | None:
        stamps = _source_stamps(info)
        source = self.load_source(info)
        if source is None:
            self._drop(key)
            return None

        template = _compiled_template(source.text, source.path, passes=self.passes)
        # A subclass may read a file `ComponentInfo` does not name, so stat it here.
        stamp = stamps.get(source.path)
        if stamp is None:
            stamp = snapshot(source.path)
        if stamp is None:
            # Without a stamp the entry could never expire, so it is not kept.
            self._drop(key)
            return template

        self._store(key, _CompiledTemplate(source.path, stamp, template))
        return template

    def _drop(self, key: _SourceKey) -> None:
        """Forget the entry under `key`, whether or not one is stored."""
        with self._lock:
            self._compiled.pop(key)

    def _store(self, key: _SourceKey, entry: _CompiledTemplate) -> None:
        with self._lock:
            self._compiled[key] = entry


def _stamp_component_anchor(
    info: ComponentInfo, context_dict: MutableMapping[str, Any]
) -> None:
    """Overwrite the form-action anchor with this component's own module path.

    Always written, so a component without `component.py` inherits no outer anchor.
    """
    context_dict[COMPONENT_MODULE_PATH_KEY] = (
        str(info.module_path) if info.module_path is not None else None
    )


def _guarded_keys(context_data: Mapping[str, Any]) -> frozenset[str]:
    """Return the names a keyless context function may not overwrite.

    A bare `render_component` has no call site, so only the reserved keys apply.
    """
    props = context_data.get(COMPONENT_PROPS_CONTEXT_KEY)
    if isinstance(props, frozenset):
        return _RESERVED_CONTEXT_KEYS | props
    return _RESERVED_CONTEXT_KEYS


def _is_slot_key(key: object) -> bool:
    """Report whether a key of any type is in the slot namespace."""
    return isinstance(key, str) and key.startswith(SLOT_KEY_PREFIX)


def _reject_collisions(
    info: ComponentInfo,
    data: dict[Any, Any],
    guarded: frozenset[str],
    func: Callable[..., Any] | None = None,
) -> None:
    """Refuse a keyless dict that would silently overwrite a guarded name."""
    if data.keys().isdisjoint(guarded) and not any(_is_slot_key(key) for key in data):
        return
    conflicts = tuple(
        sorted(key for key in data if key in guarded or _is_slot_key(key))
    )
    function = "" if func is None else callable_name(func)
    raise ComponentContextConflictError(info.name, function, conflicts)


class _Unrun(Enum):
    """The result a context function has not produced yet, so `_run` calls it."""

    TOKEN = auto()


_UNRUN: Final = _Unrun.TOKEN


class _ContextRun:
    """The context functions of one component render, run in order on demand.

    An access check runs the functions up to the one it reads, and the render the rest.
    """

    __slots__ = (
        "cache",
        "collector",
        "context_data",
        "functions",
        "guarded",
        "info",
        "keyed",
        "position",
        "request",
        "serialized",
        "shielded",
        "stack",
    )

    def __init__(
        self,
        info: ComponentInfo,
        context_data: MutableMapping[str, Any],
        request: HttpRequest | None,
        found: ContextLookup,
    ) -> None:
        """Start before the first function `found` holds, writing into `context_data`.

        The cache is a copy, so what one instance resolves from its props stays its own.
        """
        self.info = info
        self.context_data = context_data
        self.request = request
        self.functions = found.functions
        self.shielded = found.shielded
        self.keyed = found.keyed
        self.position = 0
        self.collector: AssetCollector | None = context_data.get(COLLECTOR_KEY)
        self.guarded = _guarded_keys(context_data)
        self.cache = DependencyCache(backing_dict=dict(render_dep_cache(request)))
        self.stack: list[str] = []
        self.serialized: list[tuple[str, object, JsonSerializer | None]] = []

    def pending(self, key: str) -> bool:
        """Return whether a function not run yet registers under `key`."""
        return any(func.key == key for func in self.functions[self.position :])

    def run_to(self, key: str | None = None) -> None:
        """Run the functions in order until the one under `key`, or all of them."""
        functions = self.functions
        while self.position < len(functions):
            ctx_func = functions[self.position]
            self.position += 1
            self._run(ctx_func)
            if key is not None and ctx_func.key == key:
                return

    def finish(self) -> None:
        """Run the functions left and hand what they serialize to the page collector.

        The serialized values wait for the grant, so a denied render publishes none.
        """
        self.run_to()
        collector = self.collector
        if collector is None:
            return
        for key, value, serializer in self.serialized:
            collector.add_js_context(key, value, serializer=serializer)

    def _run(self, ctx_func: ContextFunction, result: object = _UNRUN) -> None:
        """Run one context function, or take the `result` it awaited, and store it.

        A keyless one leaves out the names keyed functions own, as a page does.
        """
        if result is _UNRUN:
            resolved = current_resolver().resolve_with_template_context(
                ctx_func.func,
                request=self.request,
                template_context=self.context_data,
                _cache=self.cache,
                _stack=self.stack,
            )
            result = ctx_func.func(**resolved)
        if ctx_func.key is None:
            if isinstance(result, dict):
                _reject_collisions(self.info, result, self.guarded, ctx_func.func)
                shielded = self.shielded
                self.context_data.update(
                    {k: v for k, v in result.items() if k not in shielded}
                    if shielded
                    else result
                )
                if ctx_func.serialize:
                    self.serialized.extend(
                        (k, v, ctx_func.serializer)
                        for k, v in result.items()
                        if k not in self.keyed
                    )
            return
        self.context_data[ctx_func.key] = result
        if ctx_func.serialize:
            self.serialized.append((ctx_func.key, result, ctx_func.serializer))


def _resolution_context(
    request: HttpRequest | None,
    context_data: Mapping[str, Any],
    cache: DependencyCache,
    stack: list[str],
) -> ResolutionContext:
    """Return the context a template-context resolve builds, for the async path."""
    return ResolutionContext(
        request=request,
        form=context_data.get("form"),
        url_kwargs={},
        context_data=context_data,
        cache=cache,
        stack=stack,
    )


class _BridgedContextRun(_ContextRun):
    """A context run holding an async function, bridged from its first to its last.

    The sync functions around that span run on the rendering thread with no hop.
    """

    __slots__ = ()

    @override
    def run_to(self, key: str | None = None) -> None:
        """Run the functions in order until the one under `key`, one bridge at most."""
        functions = self.functions
        end = self._end(key)
        awaited = [i for i in range(self.position, end) if functions[i].is_async]
        if awaited:
            self._run_through(awaited[0])
            last = awaited[-1] + 1
            bridge(self.info, lambda: self._arun_through(last))
        self._run_through(end)

    def _end(self, key: str | None) -> int:
        """Return the index past the next function under `key`, or past the last one."""
        functions = self.functions
        if key is not None:
            for index in range(self.position, len(functions)):
                if functions[index].key == key:
                    return index + 1
        return len(functions)

    def _run_through(self, end: int) -> None:
        """Run the functions before index `end` on this thread, in order."""
        functions = self.functions
        while self.position < end:
            ctx_func = functions[self.position]
            self.position += 1
            self._run(ctx_func)

    async def _arun_through(self, end: int) -> None:
        functions = self.functions
        active = current_resolver()
        while self.position < end:
            ctx_func = functions[self.position]
            self.position += 1
            context = _resolution_context(
                self.request, self.context_data, self.cache, self.stack
            )
            self._run(ctx_func, await active.acall(ctx_func.func, context))


def _context_run(
    info: ComponentInfo,
    module_path: Path,
    context_data: MutableMapping[str, Any],
    request: HttpRequest | None,
) -> _ContextRun | None:
    """Return a run over the context functions of `info`, `None` when it has none.

    Functions reading each other in a circle are refused before any of them runs.
    """
    found = component.lookup(module_path)
    if not found.functions:
        return None
    if found.cycle:
        raise ComponentContextCycleError(found.cycle, module_path)
    if found.awaiting:
        return _BridgedContextRun(info, context_data, request, found)
    return _ContextRun(info, context_data, request, found)


def _url_object_error(model: type[Model], module_path: Path) -> TypeError:
    """Return the error an `obj=DObject[...]` bound to a `component.py` raises."""
    return TypeError(
        f"The access of {module_path} checks a permission on a "
        f"{model._meta.label} row a URL names, and a component has no URL. Name a "
        "context with component.permission_required(perm, obj='name') instead."
    )


def _context_object(
    info: ComponentInfo,
    context_data: Mapping[str, Any],
    run: _ContextRun | None,
    name: AccessObject,
) -> object:
    """Return the context `name` an `obj=` of `info` reads, running what produces it.

    A name no keyed context gives runs them all, since a keyless one may spread it.
    """
    module_path = cast("Path", info.module_path)
    if not isinstance(name, str):
        raise _url_object_error(name, module_path)
    if run is not None and run.pending(name):
        run.run_to(name)
    elif run is not None and name not in context_data:
        run.run_to()
    if name in context_data:
        return context_data[name]
    raise UnknownAccessObjectError(name, module_path)


def _shown(info: ComponentInfo, decision: AccessDecision) -> bool:
    """Return whether a ruled `info` may render, marking the guarded render passed."""
    if decision is not GRANTED:
        return False
    attempt = current_attempt.get()
    if attempt is not None and attempt.info is info:
        attempt.granted = True
    return True


def _unloaded(module_path: Path) -> str:
    """Render nothing for a `component.py` that did not load, raising it when loud.

    Its access declarations are unknown, so its template would show to anyone.
    """
    error = last_load_error(module_path)
    if error is not None and fail_loudly():
        raise ComponentModuleImportError(module_path) from error
    return ""


def render_error_template(
    info: ComponentInfo,
    template: Template,
    context_data: Mapping[str, Any],
    request: HttpRequest | None,
) -> str:
    """Render the `error.djx` of `info` with the anchor and request its body gets."""
    context_dict = dict(context_data)
    _stamp_component_anchor(info, context_dict)
    if request is not None:
        context_dict[REQUEST_KEY] = request
    return template.render(RenderContext(context_dict, request))


class ComponentRenderStrategy(Protocol):
    """Optional render path for a `ComponentInfo`."""

    def can_render(self, info: ComponentInfo) -> bool:
        """Return True when this strategy handles `info`."""
        raise NotImplementedError

    def render(
        self,
        info: ComponentInfo,
        context_data: Mapping[str, Any],
        request: HttpRequest | None,
    ) -> str:
        """Return the rendered HTML for `info`.

        A strategy copies `context_data`, so the caller's mapping is left alone.
        """
        raise NotImplementedError


class SimpleComponentRenderer:
    """Uses the template string only (no `component.py`)."""

    def __init__(self, template_loader: ComponentTemplateLoader) -> None:
        """Bind this renderer to a shared `ComponentTemplateLoader`."""
        self._loader = template_loader

    def can_render(self, info: ComponentInfo) -> bool:
        """Return True for simple components and for missing module files."""
        return info.is_simple or info.module_path is None

    def render(
        self,
        info: ComponentInfo,
        context_data: Mapping[str, Any],
        request: HttpRequest | None,
    ) -> str:
        """Render `info` by plain template string rendering."""
        template = self._loader.load_template(info)
        if template is None:
            return ""
        scope = _scoped(context_data, request)
        _stamp_component_anchor(info, scope)
        if request is not None and REQUEST_KEY not in scope:
            scope[REQUEST_KEY] = request
        context = scope.context(request)
        return rendered(template, functools.partial(template.render, context))


class CompositeComponentRenderer:
    """Uses `render()` in `component.py` when present, otherwise the template."""

    def __init__(self, template_loader: ComponentTemplateLoader) -> None:
        """Bind the renderer to the shared template loader."""
        self._template_loader = template_loader

    def can_render(self, info: ComponentInfo) -> bool:
        """Return True for composite components with a loadable `component.py`."""
        return not info.is_simple and info.module_path is not None

    def render(
        self,
        info: ComponentInfo,
        context_data: Mapping[str, Any],
        request: HttpRequest | None,
    ) -> str:
        """Render `info` via `component.py:render` or fall back to the template.

        Under a request scope a render that resolves takes a layer of its own unit.
        """
        module_path = info.module_path
        if module_path is None:
            return ""
        loaded = component_load(module_path)
        memo = request_memo.get()
        if memo is None or not loaded.resolves:
            return self._render(info, module_path, loaded, context_data, request)
        token = request_memo.set(memo.instance())
        try:
            return self._render(info, module_path, loaded, context_data, request)
        finally:
            request_memo.reset(token)

    def templated(self, info: ComponentInfo) -> bool:
        """Whether `info` renders its template, as its module names no `render`."""
        path = info.module_path
        module = None if path is None else load_component_module(path)
        return not callable(getattr(module, "render", None))

    def _render(
        self,
        info: ComponentInfo,
        module_path: Path,
        loaded: Loaded,
        context_data: Mapping[str, Any],
        request: HttpRequest | None,
    ) -> str:
        module = loaded.module
        if module is None:
            return _unloaded(module_path)

        render_func = getattr(module, "render", None)
        if callable(render_func):
            lookup = functools.partial(_context_object, info, context_data, None)
            decision = decide(info, request, lookup)
            if decision is not OPEN and not _shown(info, decision):
                return ""
            if loaded.awaiting:
                return marked(
                    functools.partial(
                        self._render_bridged, info, render_func, context_data, request
                    )
                )
            return marked(
                functools.partial(
                    self._render_with_function, render_func, context_data, request
                )
            )

        return self._render_with_template(info, module_path, context_data, request)

    def _render_with_function(
        self,
        render_func: Callable[..., Any],
        context_data: Mapping[str, Any],
        request: HttpRequest | None,
    ) -> str:
        cache = DependencyCache()
        stack: list[str] = []

        # No provider writes to the mapping, so it passes straight through.
        resolved = current_resolver().resolve_with_template_context(
            render_func,
            request=request,
            template_context=context_data,
            _cache=cache,
            _stack=stack,
        )

        result = render_func(**resolved)

        if isinstance(result, HttpResponse):
            return result.content.decode()
        return str(result)

    def _render_bridged(
        self,
        info: ComponentInfo,
        render_func: Callable[..., Any],
        context_data: Mapping[str, Any],
        request: HttpRequest | None,
    ) -> str:
        """Await an `async def render` inside one bridge, its arguments resolved too."""
        context = _resolution_context(request, context_data, DependencyCache(), [])
        result = bridge(info, lambda: current_resolver().acall(render_func, context))
        if isinstance(result, HttpResponse):
            return result.content.decode()
        return str(result)

    def _template_context(
        self,
        info: ComponentInfo,
        context_data: Mapping[str, Any],
        request: HttpRequest | None,
    ) -> ComponentScope:
        """Return the scope a template render of `info` starts from."""
        scope = _scoped(context_data, request)
        _stamp_component_anchor(info, scope)
        if request is not None:
            scope[REQUEST_KEY] = request
        return scope

    def _render_with_template(
        self,
        info: ComponentInfo,
        module_path: Path,
        context_data: Mapping[str, Any],
        request: HttpRequest | None,
    ) -> str:
        template = self._template_loader.load_template(info)
        if template is None:
            return ""

        scope = self._template_context(info, context_data, request)
        run = _context_run(info, module_path, scope, request)
        decision = decide(
            info, request, functools.partial(_context_object, info, scope, run)
        )
        if decision is not OPEN and not _shown(info, decision):
            return ""
        if run is not None:
            run.finish()

        context = scope.context(request)
        return rendered(template, functools.partial(template.render, context))


# The shipped strategies mark the links of what they render themselves.
_MARKING: Final = (SimpleComponentRenderer, CompositeComponentRenderer)


class ComponentRenderer:
    """Picks the first renderer that accepts this component."""

    def __init__(self, strategies: Sequence[ComponentRenderStrategy]) -> None:
        """Bind the renderer to an ordered list of render strategies."""
        self._strategies = strategies
        self._marking = [(s, type(s) in _MARKING) for s in strategies]

    def render(
        self,
        info: ComponentInfo,
        context_data: Mapping[str, Any],
        request: HttpRequest | None = None,
    ) -> str:
        """Return HTML from the first matching render strategy.

        A strategy of the project has its output marked whole, as its markup is unseen.
        """
        for strategy, marking in self._marking:
            if not strategy.can_render(info):
                continue
            if marking:
                return strategy.render(info, context_data, request)
            return marked(
                functools.partial(strategy.render, info, context_data, request)
            )
        return ""

    def templated(self, info: ComponentInfo) -> bool:
        """Whether a render of `info` writes its template alone, which a plan can read.

        A `render()` function or a project strategy writes markup no source shows.
        """
        for strategy in self._strategies:
            if not strategy.can_render(info):
                continue
            if type(strategy) is SimpleComponentRenderer:
                return True
            if type(strategy) is CompositeComponentRenderer:
                return strategy.templated(info)
            return False
        return True


_DASH_BEFORE_DASH = re.compile(r"-(?=-)")


def comment_safe(text: str) -> str:
    """Break every `--` run so `text` cannot terminate an HTML comment early.

    An odd run would still close it, so a space follows each dash before a dash.
    """
    return _DASH_BEFORE_DASH.sub("- ", text)


__all__ = [
    "CachedComponentTemplateLoader",
    "ComponentContext",
    "ComponentRenderStrategy",
    "ComponentRenderer",
    "ComponentScope",
    "ComponentTemplateLoader",
    "CompositeComponentRenderer",
    "SimpleComponentRenderer",
    "TemplateSource",
    "comment_safe",
    "render_error_template",
]
