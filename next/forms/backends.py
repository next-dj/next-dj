"""Backend abstractions and in-memory registry for form actions."""

import hashlib
import os
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path, PurePath
from typing import (
    TYPE_CHECKING,
    Any,
    Final,
    Protocol,
    TypedDict,
    cast,
    override,
    runtime_checkable,
)

from django.contrib.auth.decorators import login_not_required
from django.core.exceptions import ImproperlyConfigured
from django.http import Http404
from django.urls import get_script_prefix, path
from django.utils.module_loading import import_string
from django.views.decorators.http import require_http_methods

from next.caches import SETTINGS, BoundedCache
from next.conf.merge import FROZEN_DEFAULTS
from next.transactions import AtomicOverride, skip_atomic_requests
from next.utils import app_holding, resolve_base_dir

from .autodiscover import declare_every_action
from .dispatch import FormActionDispatch
from .dispatch.responses import ActionOutcome
from .errors import FormActionNotFoundError
from .registration import registration_diagnostics
from .rendering import ErrorRenderParams, render_form_page_with_errors
from .signals import action_registered
from .transport import ACTION_KIND
from .uid import URL_NAME_FORM_ACTION, reverse_form_action


if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from django import forms as django_forms
    from django.forms import BaseForm, BaseFormSet
    from django.http import HttpRequest, HttpResponse, HttpResponseBase
    from django.urls import URLPattern

    from .transport import Transport
    from .wizard import FormWizard


# Memoised by raw path because both hit a syscall per registration and scoped lookup.
_resolved_path_cache: BoundedCache[str, str] = BoundedCache(depends=())
_dotted_module_cache: BoundedCache[str, str] = BoundedCache(depends=())


def _resolved_path_str(file_path: str) -> str:
    """Return the resolved absolute path string, memoised by raw path."""
    resolved = _resolved_path_cache.get(file_path)
    if resolved is None:
        resolved = str(Path(file_path).resolve())
        _resolved_path_cache[file_path] = resolved
    return resolved


def file_to_dotted_module(file_path: str) -> str:
    """Return a dotted module name by walking up while __init__.py exists."""
    cached = _dotted_module_cache.get(file_path)
    if cached is not None:
        return cached
    p = Path(_resolved_path_str(file_path))
    parts: list[str] = [p.stem]
    directory = p.parent
    while (directory / "__init__.py").exists():
        parts.append(directory.name)
        directory = directory.parent
    parts.reverse()
    dotted = ".".join(parts)
    _dotted_module_cache[file_path] = dotted
    return dotted


def _tree_relative_key(resolved: str) -> str | None:
    """Return `<app label>:<path>` or `:<path>` under BASE_DIR, None outside both.

    The deepest installed app wins, as its label survives a move of the whole checkout.
    """
    held = app_holding(resolved, resolved=True)
    if held is not None:
        return f"{held[0]}:{held[1]}"
    base_dir = resolve_base_dir()
    if base_dir is None:
        return None
    root = _resolved_path_str(str(base_dir)).rstrip(os.sep) + os.sep
    if not resolved.startswith(root):
        return None
    return f":{PurePath(resolved[len(root) :]).as_posix()}"


def _action_keys(file_path: str, scope: str) -> tuple[str, str]:
    """Return the registry key a page lookup carries and the scope key, from one path.

    A page keys the registry by its absolute path, a shared action by its module.
    """
    if scope != "page":
        dotted = file_to_dotted_module(file_path)
        return dotted, dotted
    resolved = _resolved_path_str(file_path)
    return resolved, _tree_relative_key(resolved) or resolved


def scope_key_for(file_path: str, scope: str) -> str:
    """Return the scope key the action uid and wizard storage hash, stable across hosts.

    A page file outside every app and BASE_DIR keeps its absolute path.
    """
    return _action_keys(file_path, scope)[1]


def _handler_fingerprint(
    handler: "Callable[..., Any]", file_path: str
) -> tuple[str, str]:
    """Return the declaring file and the qualname that identify a handler across loads.

    The module name stays out, since one file may run under two, as a page does.
    """
    qualname = getattr(handler, "__qualname__", "") or getattr(handler, "__name__", "")
    return (_resolved_path_str(file_path), str(qualname))


def record_possible_collision(
    action_name: str,
    old_handler: "Callable[..., Any]",
    new_handler: "Callable[..., Any]",
    *,
    old_file: str,
    new_file: str,
) -> None:
    """Record a collision when a name is re-registered with a distinct definition."""
    if old_handler is new_handler:
        return
    old_fp = _handler_fingerprint(old_handler, old_file)
    new_fp = _handler_fingerprint(new_handler, new_file)
    if old_fp == new_fp:
        return
    registration_diagnostics.action_collisions.setdefault(action_name, {old_fp}).add(
        new_fp
    )


@dataclass(frozen=True, slots=True)
class ActionGuard:
    """Access requirements enforced before a form action dispatches."""

    login_required: bool = False
    permissions: tuple[str, ...] = ()


def build_action_guard(
    *,
    login_required: bool = False,
    permission_required: "str | Iterable[str] | None" = None,
) -> ActionGuard | None:
    """Return an `ActionGuard` for the declared requirements, or None when unset."""
    if permission_required is None:
        permissions: tuple[str, ...] = ()
    elif isinstance(permission_required, str):
        permissions = (permission_required,)
    else:
        permissions = tuple(permission_required)
    if not login_required and not permissions:
        return None
    return ActionGuard(login_required=bool(login_required), permissions=permissions)


class _ActionIdentity(TypedDict):
    """The keys every registration stores, whatever the action dispatches to."""

    name: str
    uid: str
    file_path: str
    scope: str


class ActionMeta(_ActionIdentity, total=False):
    """Per-action data stored in the registry backend."""

    handler: "Callable[..., Any] | None"
    form_class: "type[django_forms.Form] | Callable[..., Any] | None"
    wizard_class: "type[FormWizard] | None"
    guard: ActionGuard | None
    public: bool
    requires_runtime: bool
    transport: "Transport"
    atomic: AtomicOverride


@dataclass(frozen=True, slots=True)
class RegistryBackendSnapshot:
    """An immutable copy of a registry backend's action maps for rollback."""

    registry: "dict[tuple[str, str], ActionMeta]"
    uid_to_name: "dict[str, tuple[str, str]]"
    name_index: "dict[str, tuple[str, str]]"


@dataclass(frozen=True)
class ActionRegistration:
    """A form action to register with its name, declaration site, and target.

    One of `handler`, `form_class` or `wizard_class` is the target, or a handler+form.
    """

    name: str
    file_path: str
    scope: str
    handler: "Callable[..., Any] | None" = None
    form_class: "type[django_forms.Form] | Callable[..., Any] | None" = None
    wizard_class: "type[FormWizard] | None" = None
    guard: ActionGuard | None = None
    public: bool = False
    """Whether the action is declared open to everyone its origin page admits."""
    requires_runtime: bool = False
    """Whether every form posting here submits through the client runtime."""
    transport: "Transport" = "http"
    """Whether the action also answers through a tunnel, `"any"`, or HTTP alone."""
    atomic: AtomicOverride | None = None
    """The transaction the action runs in, `None` for the method rule of the view."""
    claims_name_binding: bool = False
    """Whether this registration takes over lookups that carry no page scope.

    Registrations are first-wins on a bare name, so an action declared later
    under an already-registered name stays reachable only through its own
    page scope. A registration that claims the binding rebinds the name to
    itself instead, so a test override displaces the action it replaces.
    """


_SHAPER_OPTION: Final = "SHAPER"
_DEFAULT_SHAPER: Final[str] = FROZEN_DEFAULTS["FORM_ACTION_BACKENDS"][0]["OPTIONS"][
    _SHAPER_OPTION
]


@runtime_checkable
class ResponseShaper(Protocol):
    """The strategy a form backend asks before its default response envelope."""

    def shape(
        self,
        backend: "FormActionBackend",
        request: "HttpRequest",
        outcome: ActionOutcome,
    ) -> "HttpResponseBase | None":
        """Return the response for one outcome, `None` to leave it to the default."""

    def validate(
        self,
        backend: "FormActionBackend",
        request: "HttpRequest",
        form: "BaseForm | BaseFormSet[BaseForm]",
        *,
        action_name: str,
        uid: str,
        wizard: "FormWizard | None",
    ) -> "HttpResponse | None":
        """Return the answer of a validate-only pass, `None` when none was asked."""


def _load_shaper(dotted: object) -> ResponseShaper:
    """Return an instance of the response shaper class `dotted` names."""
    if not isinstance(dotted, str):
        msg = (
            "OPTIONS['SHAPER'] of a form action backend names a ResponseShaper "
            f"class by dotted path, got {dotted!r}."
        )
        raise ImproperlyConfigured(msg)
    try:
        shaper_class = import_string(dotted)
    except ImportError as exc:
        msg = (
            f"OPTIONS['SHAPER'] {dotted!r} of a form action backend could not be "
            f"imported: {exc}"
        )
        raise ImproperlyConfigured(msg) from exc
    if isinstance(shaper_class, type):
        try:
            shaper = shaper_class()
        except TypeError as exc:
            msg = (
                f"OPTIONS['SHAPER'] {dotted!r} of a form action backend cannot be "
                f"built without arguments: {exc}"
            )
            raise ImproperlyConfigured(msg) from exc
        if isinstance(shaper, ResponseShaper):
            return shaper
    msg = (
        f"OPTIONS['SHAPER'] {dotted!r} of a form action backend is not a "
        "ResponseShaper class, whose instances define shape() and validate()."
    )
    raise ImproperlyConfigured(msg)


class FormActionBackend(ABC):
    """Storage and HTTP dispatch for `@action` handlers."""

    _shaper_path: object = _DEFAULT_SHAPER

    def __init__(self, config: "Mapping[str, Any] | None" = None) -> None:
        """Keep the response shaper path the entry names under `OPTIONS["SHAPER"]`.

        A subclass that never calls this answers through the default shaper.
        """
        options = None if config is None else config.get("OPTIONS")
        if options is not None and isinstance(options, Mapping):
            self._shaper_path = options.get(_SHAPER_OPTION, _DEFAULT_SHAPER)

    @cached_property
    def shaper(self) -> ResponseShaper:
        """Return the response shaper `OPTIONS["SHAPER"]` names, resolved once.

        Built without a lock, so a shaper must be stateless or safe to build twice.
        """
        return _load_shaper(self._shaper_path)

    @abstractmethod
    def register_action(self, registration: ActionRegistration) -> None:
        """Record an action from the decorator or __init_subclass__.

        Only `FormActionManager.register_action` moves the URL-pattern cache token.
        """

    @abstractmethod
    def get_action_url(self, action_name: str, *, page_path: str | None = None) -> str:
        """Return the reverse URL for `action_name`."""

    @abstractmethod
    def generate_urls(self) -> "list[URLPattern]":
        """Return URLconf entries for this backend.

        Each call returns the same view objects, as `next.urls.E020` compares identity.
        """

    @abstractmethod
    def dispatch(self, request: "HttpRequest", uid: str) -> "HttpResponseBase":
        """Run the handler for `uid`.

        Returns `HttpResponseBase` since a guarded origin page may answer with its own.
        """

    def get_meta(
        self, action_name: str, page_path: str | None = None
    ) -> "ActionMeta | None":
        """Return optional per-action metadata for subclasses.

        A `page_path` lookup returns that path's meta or the shared fallback only.
        """
        del action_name, page_path
        return None

    def iter_actions(self) -> "Iterable[ActionMeta]":
        """Yield the metadata of every action this backend owns."""
        return ()

    def clear_registry(self) -> None:
        """Drop every action this backend stores, for test isolation.

        A stateless backend answering from its source has nothing to drop.
        """
        return

    def snapshot(self) -> object:
        """Return an opaque token holding the actions this backend stores.

        The token goes back into `restore` untouched, None means no state to snapshot.
        """
        return None

    def restore(self, snapshot: object) -> None:
        """Put back the actions captured by a token from `snapshot`."""
        del snapshot

    def render_invalid_page(
        self,
        request: "HttpRequest",
        action_name: str,
        form: "BaseForm | BaseFormSet[BaseForm] | None",
        page_file_path: "Path | None" = None,
        url_kwargs: dict[str, object] | None = None,
        overrides: dict[str, object] | None = None,
        *,
        uid: str | None = None,
    ) -> str:
        """Return the full origin-page HTML for a failed validation.

        The `uid` names the dispatched action, which a component may declare.
        """
        del request, action_name, form, page_file_path, url_kwargs, overrides, uid
        return ""

    def shape_response(
        self, request: "HttpRequest", outcome: ActionOutcome
    ) -> "HttpResponseBase":
        """Turn one pipeline outcome into the HTTP response.

        The response shaper answers first, the default envelope takes what it declines.
        """
        shaped = self.shaper.shape(self, request, outcome)
        if shaped is not None:
            return shaped
        return FormActionDispatch.shape_response(self, request, outcome)


def _make_uid_for_action(scope_key: str, name: str) -> str:
    """Return a stable short id derived from scope_key and action name."""
    reverse_name = f"next:form:{scope_key}:{name}"
    raw = reverse_name.encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def _action_meta(registration: ActionRegistration, uid: str) -> ActionMeta:
    """Return the registry entry of one registration, its unset keys omitted.

    Every reader goes through `.get()`, and a slim meta keeps teardown proportional.
    """
    meta: ActionMeta = {
        "name": registration.name,
        "uid": uid,
        "file_path": registration.file_path,
        "scope": registration.scope,
    }
    if registration.handler is not None:
        meta["handler"] = registration.handler
    if registration.form_class is not None:
        meta["form_class"] = registration.form_class
    if registration.wizard_class is not None:
        meta["wizard_class"] = registration.wizard_class
    if registration.guard is not None:
        meta["guard"] = registration.guard
    if registration.public:
        meta["public"] = True
    if registration.requires_runtime:
        meta["requires_runtime"] = True
    if registration.transport != "http":
        meta["transport"] = registration.transport
    if registration.atomic is not None:
        meta["atomic"] = registration.atomic
    return meta


def declaring_files(
    backends: "Iterable[FormActionBackend]", action_name: str
) -> list[str]:
    """Return the files whose registered action carries `action_name`."""
    return [
        meta["file_path"]
        for backend in backends
        for meta in backend.iter_actions()
        if meta.get("name") == action_name
    ]


class _DispatchView(Protocol):
    """The dispatch view, marked so `manage.py permissions` defers to the action rows.

    `next_access_kind` names the endpoint kind whose own rules decide each request.
    """

    next_access_kind: str

    def __call__(self, request: "HttpRequest", uid: str) -> "HttpResponseBase": ...


class RegistryFormActionBackend(FormActionBackend):
    """In-memory actions behind one dispatcher path keyed by UID."""

    def __init__(self, _config: "Mapping[str, Any] | None" = None) -> None:
        """Create an empty action map answering through the shaper `_config` names."""
        super().__init__(_config)
        self._registry: dict[tuple[str, str], ActionMeta] = {}
        self._uid_to_name: dict[str, tuple[str, str]] = {}
        self._name_index: dict[str, tuple[str, str]] = {}
        self._url_cache: BoundedCache[tuple[str, str], str] = BoundedCache(
            depends=(SETTINGS,)
        )

    @override
    def clear_registry(self) -> None:
        """Drop every registered action and reset the UID index. For test isolation.

        Rebinding keeps an escaped FormActionNotFoundError's raise-time candidates view.
        """
        self._registry = {}
        self._uid_to_name = {}
        self._name_index = {}
        self._url_cache = BoundedCache(depends=(SETTINGS,))

    @override
    def snapshot(self) -> "RegistryBackendSnapshot":
        """Capture the registered actions so a later `restore` rolls them back.

        Lets a test restore the registry without reaching into its private maps.
        """
        return RegistryBackendSnapshot(
            registry=dict(self._registry),
            uid_to_name=dict(self._uid_to_name),
            name_index=dict(self._name_index),
        )

    @override
    def restore(self, snapshot: object) -> None:
        """Restore the registered actions captured by `snapshot`.

        A token this backend never handed out is refused rather than half-applied.
        """
        if not isinstance(snapshot, RegistryBackendSnapshot):
            msg = (
                f"{type(self).__name__}.restore expects the token its own "
                f"snapshot() returned, got {type(snapshot).__name__}."
            )
            raise TypeError(msg)
        self._registry = dict(snapshot.registry)
        self._uid_to_name = dict(snapshot.uid_to_name)
        self._name_index = dict(snapshot.name_index)
        self._url_cache = BoundedCache(depends=(SETTINGS,))

    @override
    def register_action(self, registration: ActionRegistration) -> None:
        """Store handler, form_class, or wizard_class and a stable uid for the name."""
        name = registration.name
        file_path = registration.file_path
        scope = registration.scope
        handler = registration.handler
        form_class = registration.form_class
        wizard_class = registration.wizard_class
        scope_key, stable_key = _action_keys(file_path, scope)
        uid = _make_uid_for_action(stable_key, name)
        existing_key = self._uid_to_name.get(uid)
        if existing_key is not None and existing_key != (scope_key, name):
            msg = (
                f"Form action UID collision: {existing_key!r} and "
                f"({scope_key!r}, {name!r}) both hash to {uid!r}. "
                "Rename one of them."
            )
            raise ImproperlyConfigured(msg)
        self._uid_to_name[uid] = (scope_key, name)

        key = (scope_key, name)
        previous = self._registry.get(key)
        if previous is not None:
            old_obj = (
                previous.get("handler")
                or previous.get("form_class")
                or previous.get("wizard_class")
            )
            new_obj = handler or form_class or wizard_class
            if old_obj is not None and new_obj is not None:
                record_possible_collision(
                    f"{scope_key}:{name}",
                    old_obj,
                    new_obj,
                    old_file=previous["file_path"],
                    new_file=file_path,
                )

        self._registry[key] = _action_meta(registration, uid)
        if registration.claims_name_binding:
            bound_key = self._name_index.get(name, key)
            self._name_index[name] = key
        else:
            bound_key = self._name_index.setdefault(name, key)
        bound_meta = self._registry.get(bound_key)
        if (
            scope == "shared"
            and bound_key != key
            and bound_meta is not None
            and bound_meta["scope"] == "shared"
        ):
            registration_diagnostics.shared_name_collisions.setdefault(
                name, {bound_key[0]}
            ).add(scope_key)
        action_registered.send(
            sender=self.__class__,
            action_name=name,
            uid=uid,
            form_class=form_class,
            wizard_class=wizard_class,
            file_path=file_path,
            scope=scope,
            handler=handler,
        )

    def _fallback_meta(self, action_name: str, *, scoped: bool) -> ActionMeta | None:
        """Return the name-index entry, shared-scope only for page-scoped lookups."""
        fallback_key = self._name_index.get(action_name)
        if fallback_key is None:
            return None
        meta = self._registry.get(fallback_key)
        if meta is None:
            return None
        if scoped and meta.get("scope") != "shared":
            return None
        return meta

    @override
    def get_action_url(self, action_name: str, *, page_path: str | None = None) -> str:
        """Return the reverse URL for a registered action name."""
        meta: ActionMeta | None = None
        if page_path is not None:
            meta = self._registry.get((_resolved_path_str(page_path), action_name))
        if meta is None:
            meta = self._fallback_meta(action_name, scoped=page_path is not None)
        if meta is not None:
            # The script prefix is request-scoped and reverse() bakes it into the URL.
            cache_key = (get_script_prefix(), meta["uid"])
            url = self._url_cache.get(cache_key)
            if url is None:
                url = reverse_form_action(meta["uid"])
                self._url_cache[cache_key] = url
            return url

        raise FormActionNotFoundError(
            name=action_name,
            page_path=page_path,
            candidates=self._name_index.keys(),
            registry_empty=not self._registry,
            declared_in=lambda: declaring_files((self,), action_name),
        )

    @override
    def generate_urls(self) -> "list[URLPattern]":
        """Return the one catch-all route, mounted before any action registers.

        A miss in dispatch may still run the module that declares the posted action.
        """
        return [
            path("_next/form/<str:uid>/", self._action_view, name=URL_NAME_FORM_ACTION)
        ]

    @cached_property
    def _action_view(self) -> "Callable[..., HttpResponseBase]":
        """Return the dispatch view, built once so every URL build shares it.

        `LoginRequiredMiddleware` passes it, because dispatch applies the page rule.
        """
        view = login_not_required(require_http_methods(["GET", "POST"])(self.dispatch))
        cast("_DispatchView", view).next_access_kind = ACTION_KIND
        return skip_atomic_requests(view)

    def action_name(self, uid: str) -> str | None:
        """Return the name of the action registered under `uid`, `None` for none."""
        key = self._registered_key(uid)
        return None if key is None else key[1]

    def _registered_key(self, uid: str) -> tuple[str, str] | None:
        """Return the registry key of the action under `uid`, `None` for none."""
        key = self._uid_to_name.get(uid)
        return key if key is not None and key in self._registry else None

    @override
    def dispatch(self, request: "HttpRequest", uid: str) -> "HttpResponseBase":
        """Forward a POST request to `FormActionDispatch.dispatch`.

        A miss runs every module that may declare an action, then looks again.
        """
        key = self._registered_key(uid)
        if key is None:
            declare_every_action()
            key = self._registered_key(uid)
        if key is None:
            msg = (
                f"No form action is registered for uid {uid!r}, and no page or "
                "component module of this deployment declares it. The form comes from "
                "a page rendered before its action was renamed or removed, or the uid "
                "was never issued."
            )
            raise Http404(msg)
        meta = self._registry[key]
        return FormActionDispatch.dispatch(self, request, key[1], meta)

    @override
    def get_meta(
        self, action_name: str, page_path: str | None = None
    ) -> "ActionMeta | None":
        """Return stored `ActionMeta` for the name, if any."""
        if page_path is not None:
            key = (_resolved_path_str(page_path), action_name)
            meta = self._registry.get(key)
            if meta is not None:
                return meta

        return self._fallback_meta(action_name, scoped=page_path is not None)

    @override
    def iter_actions(self) -> "Iterable[ActionMeta]":
        """Yield every stored `ActionMeta` in registration order."""
        yield from self._registry.values()

    @override
    def render_invalid_page(
        self,
        request: "HttpRequest",
        action_name: str,
        form: "BaseForm | BaseFormSet[BaseForm] | None",
        page_file_path: "Path | None" = None,
        url_kwargs: dict[str, object] | None = None,
        overrides: dict[str, object] | None = None,
        *,
        uid: str | None = None,
    ) -> str:
        """Render validation-error HTML for a page module path.

        The `uid` finds an action a component of the page declares, keyed by its file.
        """
        if page_file_path is None:
            return ""
        key = None if uid is None else self._registered_key(uid)
        meta = (
            self.get_meta(action_name, str(page_file_path))
            if key is None
            else self._registry[key]
        )
        params = ErrorRenderParams(
            action_name=action_name,
            form=form,
            url_kwargs=url_kwargs if url_kwargs is not None else {},
            overrides=overrides,
        )
        return render_form_page_with_errors(meta, request, params, page_file_path)


__all__ = [
    "ActionGuard",
    "ActionMeta",
    "ActionRegistration",
    "FormActionBackend",
    "RegistryBackendSnapshot",
    "RegistryFormActionBackend",
    "ResponseShaper",
    "build_action_guard",
    "declaring_files",
    "file_to_dotted_module",
    "record_possible_collision",
    "scope_key_for",
]
