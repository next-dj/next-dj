"""System checks for the `LOADER` scope and the `DObject` parameters a project declares.

Annotations, routes and registries alone are read, so no user code or query runs.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final, NamedTuple

from next.checks import NEXT, register
from next.checks.common import RunMemo, raw_scope
from next.checks.urlconfs import in_urlconf
from next.components.context import component
from next.components.sources import components_listed, import_component_modules
from next.conf.checks import error_for_misfit
from next.conf.loader import SCOPE, SHAPE
from next.conf.shapes import misfits
from next.discovery import (
    discover_page_registrations,
    get_route_manager,
    iter_scanned_intercepts,
    iter_scanned_pages,
)
from next.forms.base import FORM_HOOKS
from next.forms.checks.sources import iter_registered_actions
from next.forms.wizard import WIZARD_HOOKS
from next.introspect import HINT_ERRORS, describe_callable
from next.pages.access import page_access, routed
from next.pages.context import ContextByNameProvider
from next.pages.errors import PageMetadataConflictError, PageMetadataShapeError
from next.pages.loaders import load_page_module
from next.pages.manager import page
from next.urls.markers import UrlKwargsProvider, kwarg_refusal, marker_refusal
from next.urls.parser import converted_kwargs
from next.urls.routes import page_routes

from .codes import (
    E_DEPS_DECLARATION_KWARG_UNBOUND,
    E_DEPS_MARKER_TYPE_UNREADABLE,
    E_DEPS_OBJECT_COMPONENT_URL_KWARG,
    E_DEPS_OBJECT_FORM_PARENT,
    E_DEPS_OBJECT_HINTS_UNRESOLVED,
    E_DEPS_OBJECT_MODEL_UNSCOPED,
    E_DEPS_OBJECT_PARENT_UNPROVIDED,
    E_DEPS_OBJECT_SCOPE_UNREGISTERED,
    E_DEPS_PARAMETER_UNANSWERED,
    W_DEPS_OBJECT_ROUTE_KWARG_MISSING,
)
from .context import RESERVED_KEYS
from .introspect import cached_signature, cached_type_hints, prepared_parameter
from .objects import (
    HINT_ADVICE,
    SCOPE_DEPENDENCY,
    object_kwarg,
    object_target,
    scoped_query,
    unresolved_object,
    unscoped_reason,
)
from .resolver import current_resolver


if TYPE_CHECKING:
    import inspect
    from collections.abc import Callable, Iterable, Iterator
    from pathlib import Path

    from django.core.checks import CheckMessage
    from django.db.models import Model

    from next.pages.registry import PageContextEntry
    from next.permissions.markers import Requirement
    from next.urls import RouteManager
    from next.utils import PageRoot

    from .providers import ParameterProvider


class _ObjectParam(NamedTuple):
    """One `DObject` parameter with the callable declaring it."""

    func: Callable[..., Any]
    name: str
    model: type[Model]
    parent: str | None


class _ObjectDeclaration(NamedTuple):
    """One `permission_required(obj=DObject[...])` a page answers to."""

    requirement: Requirement
    model: type[Model]


class _Address(NamedTuple):
    """A full route of a page, the kwargs it hands the page and the URLconf it is in.

    A refused route has no kwargs, and `place` is the words a message names it by.
    """

    route: str
    kwargs: frozenset[str] | None
    place: str = ""


class _PageRun(NamedTuple):
    """A routed `page.py`, the addresses it answers at, and its context order.

    The addresses differ in the kwargs they pass, and `metadata` runs after `steps`. A
    `cyclic` page has callables reading each other, so its `steps` are in no real order.
    """

    page_path: Path
    addresses: tuple[_Address, ...]
    steps: tuple[tuple[str | None, PageContextEntry], ...]
    metadata: tuple[Callable[..., Any], ...]
    objects: tuple[_ObjectDeclaration, ...]
    render: Callable[..., Any] | None = None
    cyclic: bool = False


class _ObjectSites(NamedTuple):
    """Every callable a `DObject` parameter can sit on, collected once per check run."""

    pages: tuple[_PageRun, ...]
    components: tuple[Callable[..., Any], ...]
    forms: tuple[Callable[..., Any], ...]
    dependencies: tuple[Callable[..., Any], ...]


def _object_params(func: Callable[..., Any]) -> tuple[_ObjectParam, ...]:
    """Return the `DObject` parameters of `func`, read the way the resolver reads them.

    An unreadable hint counts as absent, since the resolver falls back to the raw one.
    """
    try:
        hints = cached_type_hints(func)
    except HINT_ERRORS:
        return ()
    found: list[_ObjectParam] = []
    for name, hint in hints.items():
        target = None if name == "return" else object_target(hint)
        if target is not None:
            found.append(_ObjectParam(func, name, *target))
    return tuple(found)


def _unresolved_params(func: Callable[..., Any]) -> tuple[str, ...]:
    """Return the parameters of `func` whose unresolved string hint names `DObject`."""
    try:
        cached_type_hints(func)
    except HINT_ERRORS:
        pass
    else:
        return ()
    try:
        signature = cached_signature(func)
    except (ValueError, TypeError):
        return ()
    return tuple(
        name
        for name, param in signature.parameters.items()
        if unresolved_object(param.annotation)
    )


def _params_of(funcs: Iterable[Callable[..., Any]]) -> tuple[_ObjectParam, ...]:
    """Return the `DObject` parameters of every callable in `funcs`."""
    return tuple(param for func in funcs for param in _object_params(func))


def _metadata_callables(page_path: Path) -> tuple[Callable[..., Any], ...]:
    """Return the `@page.metadata` callables a render of `page_path` folds, root first.

    A refused chain runs none of them, and `next.pages.E023` and its kin report it.
    """
    try:
        chain = page.metadata_chain(page_path)
    except (PageMetadataShapeError, PageMetadataConflictError):
        return ()
    return tuple(source.func for source in chain.sources if source.func is not None)


def _object_declarations(page_path: Path) -> tuple[_ObjectDeclaration, ...]:
    """Return the `obj=DObject[...]` requirements the rule of `page_path` holds."""
    return tuple(
        _ObjectDeclaration(requirement, requirement.obj)
        for requirement in page_access(page_path).rule.requirements
        if isinstance(requirement.obj, type)
    )


def _render_callable(page_path: Path) -> Callable[..., Any] | None:
    """Return the `render` of the page module at `page_path`, None for none."""
    module, _error = load_page_module(page_path)
    render = getattr(module, "render", None)
    return render if callable(render) else None


def _addresses(root: PageRoot, url_path: str) -> tuple[_Address, ...]:
    """Return the first address of the page for each set of kwargs its routes pass.

    The checks read the kwargs alone, so an address passing the same ones adds nothing.
    """
    distinct: dict[tuple[frozenset[str], frozenset[str]], _Address] = {}
    for route in page_routes(root, url_path):
        distinct.setdefault(
            (route.kwargs, converted_kwargs(route.url)),
            _Address(route.url, route.kwargs, in_urlconf(route.urlconf)),
        )
    return tuple(distinct.values()) or (_Address(url_path, None),)


def _page_run(root: PageRoot, url_path: str, page_path: Path) -> _PageRun:
    """Return the run order of every context callable a render of `page_path` calls."""
    return _PageRun(
        page_path=page_path,
        addresses=_addresses(root, url_path),
        steps=page.contexts.run_order(page_path),
        metadata=_metadata_callables(page_path),
        objects=_object_declarations(page_path),
        render=_render_callable(page_path),
        cyclic=page.contexts.run_steps(page_path).cycle is not None,
    )


def _loaded_pages(route_manager: RouteManager) -> Iterator[tuple[PageRoot, str, Path]]:
    """Yield each page that loaded once, with the tree the walk found it in.

    An intercept page comes under its target trail. A bodiless `page.py` is left out.
    """
    loaded = {path for _url_path, path in discover_page_registrations(route_manager)}
    for router in route_manager.backends:
        scanned = (*iter_scanned_pages(router), *iter_scanned_intercepts(router))
        for root, url_path, page_path in scanned:
            if page_path in loaded and routed(page_path):
                loaded.discard(page_path)
                yield root, url_path, page_path


def _component_callables() -> Iterator[Callable[..., Any]]:
    """Yield every `@component.context` callable once the component modules ran."""
    if not components_listed():
        return
    import_component_modules()
    for functions in component.registry.registered().values():
        for function in functions:
            yield function.func


def _hooks(owner: object, names: Iterable[str]) -> Iterator[Callable[..., Any]]:
    """Yield the callables `owner` carries under `names`."""
    for name in names:
        hook = getattr(owner, name, None)
        if callable(hook):
            yield hook


def _form_class_callables(form_class: object) -> Iterator[Callable[..., Any]]:
    """Yield the hooks of a form class, or a form factory itself."""
    if isinstance(form_class, type):
        yield from _hooks(form_class, FORM_HOOKS)
    elif callable(form_class):
        yield form_class


def _form_callables() -> Iterator[Callable[..., Any]]:
    """Yield every handler, form factory, form hook and wizard hook registered."""
    for meta in iter_registered_actions():
        handler = meta.handler
        if handler is not None:
            yield handler
        yield from _form_class_callables(meta.form_class)
        wizard_class = meta.wizard_class
        if wizard_class is None:
            continue
        yield from _hooks(wizard_class, WIZARD_HOOKS)
        for _step, step_class in wizard_class.static_steps():
            yield from _form_class_callables(step_class)


def _collect_sites(route_manager: RouteManager) -> _ObjectSites:
    """Read every place a `DObject` parameter can sit for one check run."""
    pages = tuple(
        _page_run(root, url_path, page_path)
        for root, url_path, page_path in _loaded_pages(route_manager)
    )
    return _ObjectSites(
        pages=pages,
        components=tuple(_component_callables()),
        forms=tuple(_form_callables()),
        dependencies=tuple(current_resolver().dependencies().values()),
    )


_sites: RunMemo[_ObjectSites] = RunMemo()


def object_sites() -> _ObjectSites | None:
    """Return the `DObject` sites of the project, or None when the routers failed.

    A router that fails to build is reported once by `next.urls.E006`.
    """
    route_manager, _errors = get_route_manager()
    if route_manager is None:
        return None
    return _sites.get(route_manager, lambda: _collect_sites(route_manager))


def site_callables(sites: _ObjectSites) -> Iterator[Callable[..., Any]]:
    """Yield every callable the sites hold, each once, a page `render` included."""
    page_funcs = (entry.func for run in sites.pages for _key, entry in run.steps)
    metadata_funcs = (func for run in sites.pages for func in run.metadata)
    renders = (run.render for run in sites.pages if run.render is not None)
    every = (
        *page_funcs,
        *metadata_funcs,
        *renders,
        *sites.components,
        *sites.forms,
        *sites.dependencies,
    )
    yield from {id(func): func for func in every}.values()


def _all_params(sites: _ObjectSites) -> Iterator[_ObjectParam]:
    """Yield every `DObject` parameter the project declares."""
    for func in site_callables(sites):
        yield from _object_params(func)


def _unique(messages: Iterable[CheckMessage]) -> list[CheckMessage]:
    """Return `messages` without repeats, since one callable may register many times."""
    first: dict[str, CheckMessage] = {}
    for message in messages:
        first.setdefault(message.msg, message)
    return list(first.values())


def _site(param: _ObjectParam) -> str:
    """Name the parameter and the callable declaring it for a message."""
    return f'parameter "{param.name}" of {describe_callable(param.func)}'


def _marker(param: _ObjectParam) -> str:
    """Spell the annotation of the parameter the way a message quotes it."""
    label = param.model._meta.label
    if param.parent is None:
        return f"DObject[{label}]"
    return f'DObject[{label}, "{param.parent}"]'


def _declared_site(declaration: _ObjectDeclaration) -> str:
    """Spell an `obj=` declaration and the file making it for a message."""
    requirement = declaration.requirement
    perms = ", ".join(requirement.perms)
    label = declaration.model._meta.label
    return (
        f"permission_required({perms!r}, obj=DObject[{label}]) in {requirement.source}"
    )


def _declarations(sites: _ObjectSites) -> Iterator[_ObjectDeclaration]:
    """Yield every `obj=DObject[...]` some page answers to, each once."""
    yield from dict.fromkeys(
        declaration for run in sites.pages for declaration in run.objects
    )


def _model_sites(sites: _ObjectSites) -> Iterator[tuple[type[Model], str]]:
    """Yield the model and the spelled site of every row a `DObject` loads."""
    for param in _all_params(sites):
        yield param.model, f"{_marker(param)} on {_site(param)}"
    for declaration in _declarations(sites):
        yield declaration.model, _declared_site(declaration)


@register(NEXT)
def check_object_managers(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag a `DObject` model whose manager lacks `visible_to` (`next.deps.E001`)."""
    sites = object_sites()
    if sites is None:
        return []
    first_site: dict[type[Model], str] = {}
    for model, site in _model_sites(sites):
        first_site.setdefault(model, site)
    return [
        E_DEPS_OBJECT_MODEL_UNSCOPED.emit(
            f"{site} loads its row through {unscoped_reason(model)}", obj=model
        )
        for model, site in first_site.items()
        if scoped_query(model) is None
    ]


def _captured(address: _Address) -> str:
    """Spell the kwargs the route of `address` captures for a message."""
    return ", ".join(sorted(address.kwargs or ())) or "none"


def _lacking(run: _PageRun, kwarg: str) -> Iterator[_Address]:
    """Yield each address of the page whose route passes no `kwarg`."""
    for address in run.addresses:
        if address.kwargs is not None and kwarg not in address.kwargs:
            yield address


def _route_warning(
    run: _PageRun, address: _Address, param: _ObjectParam
) -> CheckMessage:
    """Warn about a page context `DObject` whose route captures no kwarg of its name.

    A warning, because the walk of the URLconf reads no include a lazy sequence hides.
    """
    return W_DEPS_OBJECT_ROUTE_KWARG_MISSING.emit(
        f"{_marker(param)} on {_site(param)} looks its row up by the URL kwarg "
        f'"{param.name}", but the route "{address.route}" of {run.page_path}'
        f"{address.place} captures {_captured(address)}. Rename the parameter after a "
        f"captured kwarg, add a [{param.name}] directory to the page path, or capture "
        "it in the include that mounts the tree.",
        obj=str(run.page_path),
    )


def _parent_error(run: _PageRun, param: _ObjectParam) -> CheckMessage:
    """Report a page context `DObject` whose parent no earlier context provides.

    The context order is the same at every address, so the first one stands for all.
    """
    address = run.addresses[0]
    return E_DEPS_OBJECT_PARENT_UNPROVIDED.emit(
        f"{_marker(param)} on {_site(param)} filters by the context value "
        f'"{param.parent}", which no context callable running before it on the '
        f'"{address.route}" route{address.place} provides. Declare it with '
        f'@context("{param.parent}", inherit_context=True) in an ancestor page.py.',
        obj=str(run.page_path),
    )


def _binding_messages(
    run: _PageRun, func: Callable[..., Any], provided: set[str] | None
) -> Iterator[CheckMessage]:
    """Yield the route and parent messages of the `DObject` parameters of `func`.

    No `provided` set means a keyless callable ran earlier, so no parent is judged.
    """
    for param in _object_params(func):
        for address in _lacking(run, param.name):
            yield _route_warning(run, address, param)
        parent = param.parent
        if parent is None or provided is None:
            continue
        if parent not in provided:
            yield _parent_error(run, param)


def _page_run_messages(run: _PageRun) -> Iterator[CheckMessage]:
    """Yield the binding messages of every `DObject` on one page, in run order.

    A parent after a keyless callable is unjudged, a metadata one holds on every render.
    """
    provided: set[str] = set()
    open_keys = False
    for key, entry in run.steps:
        yield from _binding_messages(run, entry.func, None if open_keys else provided)
        if key is None:
            open_keys = True
        else:
            provided.add(key)
    for func in run.metadata:
        yield from _binding_messages(run, func, None if open_keys else provided)


@register(NEXT)
def check_object_page_bindings(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag a page `DObject` with no route kwarg or parent.

    Each page is walked in its own render order, inherited ancestor callables first.
    """
    sites = object_sites()
    if sites is None:
        return []
    return _unique(
        message for run in sites.pages for message in _page_run_messages(run)
    )


@register(NEXT)
def check_object_form_parents(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag a parent `DObject` on a form handler or hook (`next.deps.E003`).

    Form dispatch resolves with no page context, so the parent is never there.
    """
    sites = object_sites()
    if sites is None:
        return []
    return _unique(
        E_DEPS_OBJECT_FORM_PARENT.emit(
            f"{_marker(param)} on {_site(param)} filters by the context value "
            f'"{param.parent}", but a form handler or hook resolves with no page '
            "context. Drop the parent and look the row up by its own URL kwarg, "
            "or load it in a page context and read it there.",
            obj=describe_callable(param.func),
        )
        for param in _params_of(sites.forms)
        if param.parent is not None
    )


@register(NEXT)
def check_object_component_contexts(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Flag a `DObject` on a `@component.context` callable (`next.deps.E004`).

    A component resolves with no URL kwargs, so the lookup never finds its pk.
    """
    sites = object_sites()
    if sites is None:
        return []
    return _unique(
        E_DEPS_OBJECT_COMPONENT_URL_KWARG.emit(
            f"{_marker(param)} on {_site(param)} looks its row up by a URL "
            "kwarg, which a component context never receives. Load the row in "
            "a page context and read it from the template context by name.",
            obj=describe_callable(param.func),
        )
        for param in _params_of(sites.components)
    )


@register(NEXT)
def check_object_scope(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag `DObject` parameters with no `scope` dependency (`next.deps.E005`).

    A project that declares no `DObject` needs no scope, so the check stays silent.
    """
    sites = object_sites()
    if sites is None:
        return []
    if current_resolver().get_dependency(SCOPE_DEPENDENCY) is not None:
        return []
    first = next(_model_sites(sites), None)
    if first is None:
        return []
    return [
        E_DEPS_OBJECT_SCOPE_UNREGISTERED.emit(
            f'{first[1]} passes the "{SCOPE_DEPENDENCY}" dependency to '
            "visible_to, and nothing registers it, so every DObject lookup fails. "
            "Register it in the deps.py of an app with "
            f'@current_resolver().dependency("{SCOPE_DEPENDENCY}"), returning the '
            "user, the tenant, or whatever visible_to accepts."
        )
    ]


def _unbound_declaration(
    run: _PageRun, address: _Address, declaration: _ObjectDeclaration
) -> CheckMessage:
    """Report an `obj=` whose model names a kwarg the route of a page lacks."""
    kwarg = object_kwarg(declaration.model)
    return E_DEPS_DECLARATION_KWARG_UNBOUND.emit(
        f'{_declared_site(declaration)} loads its row by the URL kwarg "{kwarg}", '
        f'but the route "{address.route}" of {run.page_path} under it{address.place} '
        f"captures {_captured(address)}, so every request to that page raises "
        "UnboundObjectError.",
        hint=(
            f"Name the segment [{kwarg}] or [int:{kwarg}], or capture {kwarg} in "
            "the URLconf include over the tree."
        ),
        obj=str(declaration.requirement.source),
    )


@register(NEXT)
def check_object_declarations(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag an `obj=DObject[...]` whose kwarg a page under it lacks (`next.deps.E007`).

    The kwarg is the `model_name` of the model, read like a `DObject` parameter's name.
    """
    sites = object_sites()
    if sites is None:
        return []
    return _unique(
        _unbound_declaration(run, address, declaration)
        for run in sites.pages
        for declaration in run.objects
        for address in _lacking(run, object_kwarg(declaration.model))
    )


@register(NEXT)
def check_object_hints(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag a `DObject` whose callable's type hints do not resolve (`next.deps.E006`).

    The resolver refuses such a parameter on every call, so the check names it first.
    """
    sites = object_sites()
    if sites is None:
        return []
    return [
        E_DEPS_OBJECT_HINTS_UNRESOLVED.emit(
            f'Parameter "{name}" of {describe_callable(func)} names DObject, but '
            "the type hints of that callable do not resolve, so every resolve "
            f"raises TypeError. {HINT_ADVICE}",
            obj=describe_callable(func),
        )
        for func in site_callables(sites)
        for name in _unresolved_params(func)
    ]


class _Supply(NamedTuple):
    """The names a call site hands its callables, None for a set the walk cannot read.

    `keys` are the context keys and `kwargs` the URL kwargs the site resolves with.
    """

    keys: frozenset[str] | None
    kwargs: frozenset[str] | None


_OPEN: Final = _Supply(None, None)


def _answers(
    provider: ParameterProvider, param: inspect.Parameter, supply: _Supply
) -> bool:
    """Whether `provider` may fill `param` at a site handing over `supply`.

    Only the two providers reading a name are judged, any other may answer at runtime.
    """
    verdict: object = provider.static_can_handle(param)
    if verdict is False:
        return False
    if verdict is not None:
        return True
    name = param.name
    if isinstance(provider, ContextByNameProvider):
        return supply.keys is None or name in supply.keys
    if isinstance(provider, UrlKwargsProvider):
        if name in RESERVED_KEYS:
            return False
        return supply.kwargs is None or name in supply.kwargs
    return True


def _unanswered(
    func: Callable[..., Any], supply: _Supply
) -> Iterator[tuple[str, bool]]:
    """Yield each parameter of `func` with no default that nothing at the site fills.

    Each comes with whether the hints of `func` resolved, which the advice depends on.
    """
    try:
        signature = cached_signature(func)
    except (ValueError, TypeError):
        return
    try:
        hints = cached_type_hints(func)
    except HINT_ERRORS:
        hints, resolved = {}, False
    else:
        resolved = True
    resolver = current_resolver()
    providers = resolver.providers
    for name, raw in signature.parameters.items():
        if resolver.skips(raw) or raw.default is not raw.empty:
            continue
        param, _fallback = prepared_parameter(name, raw, hints)
        if not any(_answers(provider, param, supply) for provider in providers):
            yield name, resolved


def _unanswered_error(
    func: Callable[..., Any], name: str, *, resolved: bool, where: str
) -> CheckMessage:
    """Report a parameter of `func` that nothing fills `where` it runs."""
    advice = "" if resolved else f" {HINT_ADVICE}"
    return E_DEPS_PARAMETER_UNANSWERED.emit(
        f'Parameter "{name}" of {describe_callable(func)} has no default, and nothing '
        f"fills it {where}, as no context callable running before it, URL kwarg or "
        "marker supplies that name. Fix the name, annotate it with a marker, or give "
        f"it a default.{advice}",
        obj=describe_callable(func),
    )


def _given(keys: Iterable[str | None]) -> frozenset[str] | None:
    """Return the names callables under `keys` give, None past a keyless one."""
    held = frozenset(keys)
    return None if None in held else frozenset(key for key in held if key is not None)


def _page_sites(
    run: _PageRun, address: _Address
) -> Iterator[tuple[Callable[..., Any], _Supply]]:
    """Yield every callable a render at `address` runs with the names it receives.

    Each one receives the keys of those before it, and any key past a keyless one. A
    circle of reads leaves no order to judge by, so there each receives every key.
    """
    kwargs = address.kwargs
    given = _given(key for key, _entry in run.steps) if run.cyclic else _given(())
    for key, entry in run.steps:
        yield entry.func, _Supply(given, kwargs)
        given = None if given is None else _given((*given, key))
    for func in run.metadata:
        yield func, _Supply(None, kwargs)
    if run.render is not None:
        yield run.render, _Supply(frozenset(), kwargs)


def _page_addresses(sites: _ObjectSites) -> Iterator[tuple[_PageRun, _Address]]:
    """Yield every page once per address it answers at."""
    for run in sites.pages:
        for address in run.addresses:
            yield run, address


def _unanswered_messages(sites: _ObjectSites) -> Iterator[CheckMessage]:
    """Yield an error for each parameter nothing fills, page callables first.

    A page is judged at each address, and the first one that leaves a gap is named.
    """
    seen: set[tuple[Path, int, str]] = set()
    for run, address in _page_addresses(sites):
        where = f'on the "{address.route}" route of {run.page_path}{address.place}'
        for func, supply in _page_sites(run, address):
            for name, resolved in _unanswered(func, supply):
                gap = (run.page_path, id(func), name)
                if gap not in seen:
                    seen.add(gap)
                    yield _unanswered_error(func, name, resolved=resolved, where=where)
    others = (*sites.components, *sites.forms, *sites.dependencies)
    for func in {id(func): func for func in others}.values():
        for name, resolved in _unanswered(func, _OPEN):
            yield _unanswered_error(
                func, name, resolved=resolved, where="where it runs"
            )


@register(NEXT)
def check_unanswered_parameters(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag a parameter with no default that nothing fills (`next.deps.E008`).

    A typo would otherwise raise `UnansweredParameterError` on the first request.
    """
    sites = object_sites()
    if sites is None:
        return []
    return _unique(_unanswered_messages(sites))


def _marker_refusals(
    func: Callable[..., Any], converted: frozenset[str]
) -> Iterator[str]:
    """Yield why each `DUrl` or `DQuery` parameter of `func` reads no value.

    A hint that does not resolve names no marker yet, and `next.deps.E008` reports it.
    """
    try:
        signature = cached_signature(func)
        hints = cached_type_hints(func)
    except HINT_ERRORS:
        return
    for name, raw in signature.parameters.items():
        param, _fallback = prepared_parameter(name, raw, hints)
        refusal = marker_refusal(param, converted)
        if refusal is not None:
            yield refusal


def _kwarg_refusals(
    func: Callable[..., Any], supply: _Supply, converted: frozenset[str]
) -> Iterator[str]:
    """Yield why each parameter of `func` the URL kwargs provider fills reads no value.

    The provider fills one named after a kwarg of the route that no earlier one answers.
    """
    kwargs = supply.kwargs
    if not kwargs:
        return
    try:
        signature = cached_signature(func)
        hints = cached_type_hints(func)
    except HINT_ERRORS:
        return
    resolver = current_resolver()
    for name, raw in signature.parameters.items():
        if name not in kwargs or resolver.skips(raw):
            continue
        param, _fallback = prepared_parameter(name, raw, hints)
        first = next(
            (each for each in resolver.providers if _answers(each, param, supply)), None
        )
        refusal = (
            kwarg_refusal(param, converted)
            if isinstance(first, UrlKwargsProvider)
            else None
        )
        if refusal is not None:
            yield refusal


def _unreadable_messages(sites: _ObjectSites) -> Iterator[CheckMessage]:
    """Yield an error per marker and per URL kwarg read by name as no text reads.

    A `DUrl` segment some route builds with a project converter is never judged.
    """
    converted = frozenset[str]().union(
        *(converted_kwargs(address.route) for _run, address in _page_addresses(sites))
    )
    for func in site_callables(sites):
        for refusal in _marker_refusals(func, converted):
            yield E_DEPS_MARKER_TYPE_UNREADABLE.emit(
                f"{refusal} It sits on {describe_callable(func)}, whose first call "
                "raises TypeError.",
                obj=describe_callable(func),
            )
    seen: set[tuple[int, str]] = set()
    for run, address in _page_addresses(sites):
        built = converted_kwargs(address.route)
        for func, supply in _page_sites(run, address):
            for refusal in _kwarg_refusals(func, supply, built):
                if (id(func), refusal) in seen:
                    continue
                seen.add((id(func), refusal))
                yield E_DEPS_MARKER_TYPE_UNREADABLE.emit(
                    f"{refusal} It sits on {describe_callable(func)}, whose first "
                    f'call on the "{address.route}" route of {run.page_path}'
                    f"{address.place} raises TypeError.",
                    obj=describe_callable(func),
                )


@register(NEXT)
def check_marker_types(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag a marker or a by-name URL kwarg read as no text reads (`next.deps.E009`).

    A plain one is judged where its route captures the kwarg and nothing else fills it.
    """
    sites = object_sites()
    if sites is None:
        return []
    return list(_unreadable_messages(sites))


@register(NEXT)
def check_loader_settings(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Validate the keys and the value shapes of the `LOADER` scope."""
    scope = raw_scope(SCOPE)
    if scope is None:
        return []
    prefix = f"NEXT_FRAMEWORK[{SCOPE!r}]"
    return [error_for_misfit(prefix, misfit) for misfit in misfits(scope, SHAPE)]


__all__ = [
    "check_loader_settings",
    "check_marker_types",
    "check_object_component_contexts",
    "check_object_declarations",
    "check_object_form_parents",
    "check_object_hints",
    "check_object_managers",
    "check_object_page_bindings",
    "check_object_scope",
    "check_unanswered_parameters",
]
