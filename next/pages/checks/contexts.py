"""System checks for the `@context` callables a routed `page.py` registers."""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, NamedTuple, get_origin

from django.core.checks import CheckMessage, Tags

from next.checks import NEXT, register
from next.checks.common import RegistrationSubject, RunMemo, registration_file_errors
from next.deps.errors import DependencyCycleError
from next.deps.introspect import cached_type_hints
from next.deps.reads import Analysis
from next.deps.resolver import current_resolver
from next.discovery import (
    discover_page_registrations,
    get_route_manager,
    iter_scanned_intercepts,
)
from next.introspect import HINT_ERRORS, callable_name
from next.pages.codes import (
    E_CONTEXT_CYCLE,
    E_PAGE_CONTEXT_UNCOLLECTED,
    E_PAGE_KEYLESS_CONTEXT_NOT_DICT,
    E_PAGE_KEYLESS_CONTEXT_REPEATED,
    W_CONTEXT_ASYNC_CYCLE,
    W_CONTEXT_INHERITED_READ_KEPT,
    W_CONTEXT_SYNC_READS_ASYNC,
)
from next.pages.errors import PageContextCycleError
from next.pages.loaders import PAGE_MODULE, in_page_tree
from next.pages.manager import page

from .access import tree_pages


if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from next.pages.graph import ContextGraph
    from next.pages.registry import ContextBinding
    from next.urls import RouteManager


# The file router routes only this name, so a context in any other file never runs.
_PAGE_CONTEXT_SUBJECT = RegistrationSubject(
    decorator="@context",
    anchor_name="page.py",
    render="page render",
    code=E_PAGE_CONTEXT_UNCOLLECTED,
)


class PageContexts(NamedTuple):
    """A routed `page.py`, its URL trail, and the `@context` bindings it registered."""

    url_path: str
    page_path: Path
    bindings: tuple[ContextBinding, ...]


def load_routed_pages() -> list[tuple[str, Path]] | None:
    """Import every routed `page.py` once per run and return the ones that loaded.

    `None` means the routers failed to load, which `next.urls.E006` reports.
    """
    route_manager, _init_errors = get_route_manager()
    if route_manager is None:
        return None
    return discover_page_registrations(route_manager)


_wrapped: RunMemo[tuple[tuple[str, Path], ...]] = RunMemo()


def load_wrapped_pages() -> tuple[tuple[str, Path], ...]:
    """Return the loaded pages a layout wraps, every page of an intercept left out.

    An intercept answers its zones alone, and its context is the one of its target.
    """
    route_manager, _init_errors = get_route_manager()
    return _wrapped.get(route_manager, lambda: _read_wrapped(route_manager))


def _read_wrapped(route_manager: RouteManager | None) -> tuple[tuple[str, Path], ...]:
    """Walk the intercepts of every router once and keep the routed pages outside."""
    backends = () if route_manager is None else route_manager.backends
    inside = {
        page_path
        for router in backends
        for _root, _trail, page_path in iter_scanned_intercepts(router)
    }
    return tuple(
        (url_path, page_path)
        for url_path, page_path in load_routed_pages() or []
        if page_path not in inside
    )


def loaded_page_contexts() -> list[PageContexts]:
    """Return the `@context` every routed `page.py` registered as it imported.

    The registry keys on the path importlib gave the module, so no symlink is resolved.
    """
    loaded = load_routed_pages() or []
    bindings = page.context_bindings()
    return [
        PageContexts(url_path, page_path, bindings.get(page_path, ()))
        for url_path, page_path in loaded
    ]


def _annotation_is_dict_like(annotation: object) -> bool:
    """Return True when the return annotation maps to a dict-like result."""
    if annotation is inspect.Signature.empty:
        return True
    origin = get_origin(annotation)
    candidate = annotation if origin is None else origin
    if not isinstance(candidate, type):
        return False
    try:
        return issubclass(candidate, Mapping)
    except TypeError:
        return False


def _return_annotation(func: Callable[..., Any]) -> object:
    """Return the resolved return annotation, read the way the DI resolver reads it.

    An unreadable hint counts as absent, since the resolver does not block a page on it.
    """
    try:
        return cached_type_hints(func).get("return", inspect.Signature.empty)
    except HINT_ERRORS:
        return inspect.Signature.empty


def annotation_mismatch(func: Callable[..., Any]) -> str | None:
    """Return the name of a return annotation that is not dict-like, else `None`.

    Static on purpose, since running user code at check time can hit an unmigrated DB.
    """
    annotation = _return_annotation(func)
    if _annotation_is_dict_like(annotation):
        return None
    return getattr(annotation, "__name__", None) or repr(annotation)


def _check_context_function(
    func_name: str, func: Callable[..., Any], page_path: Path
) -> CheckMessage | None:
    """Emit an error when keyless context callables are not annotated dict-like."""
    annotation_name = annotation_mismatch(func)
    if annotation_name is None:
        return None
    return E_PAGE_KEYLESS_CONTEXT_NOT_DICT.emit(
        f"Context function '{func_name}' in {page_path} "
        "must return a dictionary when registered as a keyless context "
        f"(got return annotation {annotation_name}). "
        "Annotate it '-> dict' (or a TypedDict), or register it with a key "
        "like @context('name').",
        obj=str(page_path),
    )


def _keyless_context_errors(
    page_path: Path, bindings: tuple[ContextBinding, ...]
) -> list[CheckMessage]:
    """Return the return-shape errors of the keyless `@context` of one page."""
    errors: list[CheckMessage] = []
    for binding in bindings:
        if binding.key is not None:
            continue
        error = _check_context_function(binding.name, binding.func, page_path)
        if error is not None:
            errors.append(error)
    return errors


@register(Tags.templates, NEXT)
def check_context_functions(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Require a keyless `@context` callable annotated dict-like (`next.pages.E010`)."""
    errors: list[CheckMessage] = []
    for entry in loaded_page_contexts():
        errors.extend(_keyless_context_errors(entry.page_path, entry.bindings))
    return errors


@register(Tags.templates, NEXT)
def check_context_registration_files(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Flag a `@context` no page render collects (`next.pages.E015`).

    A registration keys on the declaring file, so an imported helper binds elsewhere.
    """
    if load_routed_pages() is None:
        return []
    tree_pages()
    return registration_file_errors(
        _PAGE_CONTEXT_SUBJECT,
        registrations=page.contexts.registered_names(),
        misattributed=page.contexts.misattributed(),
    )


@register(Tags.templates, NEXT)
def check_single_keyless_context(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag a `page.py` with more than one keyless `@context` (`next.pages.E008`).

    Keyless callables share one slot, so only the last survives and runs.
    """
    errors: list[CheckMessage] = []
    pages = loaded_page_contexts()
    conflicts = page.contexts.keyless_conflicts()
    for entry in pages:
        names = conflicts.get(entry.page_path)
        if not names:
            continue
        joined = ", ".join(names)
        errors.append(
            E_PAGE_KEYLESS_CONTEXT_REPEATED.emit(
                f"page.py at {entry.page_path} registers multiple keyless @context "
                f"callables ({joined}). Only the last one runs, so the "
                "earlier ones are ignored. Give each a key like "
                "@context('name'), or merge them into a single callable.",
                obj=str(entry.page_path),
            )
        )
    return errors


def _declaring_files() -> list[tuple[Path, tuple[ContextBinding, ...]]]:
    """Return each `page.py` of the routed trees with its `@context`, body or not.

    A file with no body routes nothing, while the pages below run what it passes down.
    """
    tree_pages()
    return [
        (file_path, bindings)
        for file_path, bindings in sorted(page.context_bindings().items())
        if file_path.name == PAGE_MODULE and in_page_tree(file_path.parent)
    ]


@register(Tags.templates, NEXT)
def check_context_cycles(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Refuse callables of a file reading each other in a circle (`next.pages.E063`)."""
    cycles = (page.contexts.cycle(file_path) for file_path, _ in _declaring_files())
    return [
        E_CONTEXT_CYCLE.emit(
            str(PageContextCycleError(cycle.keys, cycle.file_path)),
            obj=str(cycle.file_path),
        )
        for cycle in cycles
        if cycle is not None
    ]


def _kept_reads(bindings: tuple[ContextBinding, ...]) -> list[tuple[str, list[str]]]:
    """Return each inheritable callable reading keys its own page keeps, with them."""
    kept = {binding.key for binding in bindings if not binding.inherits}
    analysis = Analysis(current_resolver())
    return [
        (binding.name, sorted(keys))
        for binding in bindings
        if binding.inherits
        and (keys := analysis.callable_reads(binding.func, frozenset()).keys & kept)
    ]


@register(Tags.templates, NEXT)
def check_inheritable_reads(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn of an inheritable callable reading a key its page keeps (`next.pages.W034`).

    The inheritable ones run first and alone below, so the key is never there for them.
    """
    return [
        W_CONTEXT_INHERITED_READ_KEPT.emit(
            f"The inheritable @context callable '{name}' of {file_path} reads "
            f"{', '.join(map(repr, keys))}, which the same file gives without "
            "inherit_context=True, so the callable runs before it and takes a value "
            "from elsewhere or its default.",
            hint="Declare the callable that gives the key inherit_context=True, or "
            "annotate a parameter meant for a URL segment with DUrl[...].",
            obj=str(file_path),
        )
        for file_path, bindings in _declaring_files()
        for name, keys in _kept_reads(bindings)
    ]


def _async_pages() -> list[Path]:
    """Return every routed `page.py` whose render runs an async context callable."""
    return [
        entry.page_path
        for entry in loaded_page_contexts()
        if page.contexts.awaits(entry.page_path)
    ]


def _serialising_reads(page_path: Path, graph: ContextGraph) -> list[CheckMessage]:
    """Return a warning for each sync callable naming the key of an async one.

    A serial graph overlaps nothing, so only a parallel one has an overlap to lose.
    """
    if not graph.parallel:
        return []
    warnings: list[CheckMessage] = []
    steps = graph.steps
    for index, step in enumerate(steps):
        if step.is_async:
            continue
        awaited = sorted(
            callable_name(steps[earlier].func)
            for earlier in graph.reads[index]
            if steps[earlier].is_async
        )
        if not awaited:
            continue
        warnings.append(
            W_CONTEXT_SYNC_READS_ASYNC.emit(
                f"The sync @context callable '{callable_name(step.func)}' of "
                f"{page_path} reads the async {', '.join(awaited)} by name, so it "
                "waits for them on the request thread and the callables after it "
                "cannot overlap them.",
                hint="Declare the reading callable 'async def', or pass the value "
                "it needs another way.",
                obj=str(page_path),
            )
        )
    return warnings


@register(Tags.templates, NEXT)
def check_async_context_reads(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about a sync `@context` reading an async one by name (`next.pages.W029`)."""
    warnings: list[CheckMessage] = []
    for page_path in _async_pages():
        warnings.extend(_serialising_reads(page_path, page.contexts.graph(page_path)))
    return warnings


@register(Tags.templates, NEXT)
def check_async_dependency_cycles(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn about a named-dependency cycle an async `@context` hits (`next.pages.W030`).

    The async plan compiler finds it without running anything, the render raises it.
    """
    warnings: list[CheckMessage] = []
    resolver = current_resolver()
    for page_path in _async_pages():
        for step in page.contexts.graph(page_path).steps:
            if not step.is_async:
                continue
            name = callable_name(step.func)
            try:
                resolver.awaits(step.func, key=f"{page_path}:{name}")
            except DependencyCycleError as error:
                warnings.append(
                    W_CONTEXT_ASYNC_CYCLE.emit(
                        f"The async @context callable '{name}' of {page_path} "
                        f"reaches a cycle of named dependencies: {error}",
                        hint="Break the cycle, one of the dependencies must stop "
                        "naming the other.",
                        obj=str(page_path),
                    )
                )
    return warnings


__all__ = [
    "PageContexts",
    "annotation_mismatch",
    "check_async_context_reads",
    "check_async_dependency_cycles",
    "check_context_cycles",
    "check_context_functions",
    "check_context_registration_files",
    "check_inheritable_reads",
    "check_single_keyless_context",
    "load_routed_pages",
    "load_wrapped_pages",
    "loaded_page_contexts",
]
