"""Manager for form action backends and routing."""

import types
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, override

from django.core.exceptions import ImproperlyConfigured
from django.urls import clear_url_caches

from next.backends import BackendListManager, backend_entries, load_backends
from next.caches import FRAMEWORK, SERIALS
from next.intercept import intercepts
from next.introspect import refuse_async

from .backends import FormActionBackend, declaring_files
from .build import form_action_context_callable
from .errors import FormActionNotFoundError
from .origin import url_kwargs_for_request
from .signals import form_backend_loaded


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from django.http import HttpRequest
    from django.urls import URLPattern

    from .backends import ActionMeta, ActionRegistration


type DeclarationKey = tuple[str, str, str]
"""The file, scope and name an action is declared under, one record per triple."""


@dataclass(frozen=True, slots=True)
class ActionsSnapshot:
    """The declared actions and the token each loaded backend minted for them."""

    declared: "tuple[tuple[DeclarationKey, ActionRegistration], ...]"
    tokens: tuple[tuple[FormActionBackend, object], ...]


type Routes = tuple[tuple[str, str | None], ...]
"""The route and the name of each action pattern, which `reverse()` reads."""

_HELD: Final[ContextVar[bool]] = ContextVar("next_form_routes_held", default=False)
"""Whether a resolver populates on this context, so a route check waits for its end."""


_PLAIN_FORM_HOOKS: Final = ("get_initial", "get_success_message")
"""Hooks dispatch calls on a plain Django form, refused when it registers."""


def _routes(patterns: "Iterable[URLPattern]") -> Routes:
    """Return the route and the name of each pattern, the part `reverse()` reads."""
    return tuple((str(pattern.pattern), pattern.name) for pattern in patterns)


def _refuse_async_registration(registration: "ActionRegistration") -> None:
    """Refuse an async handler, form class factory or hook of a plain Django form.

    `BaseForm`, `BaseModelForm` and `FormWizard` refuse their hooks at class creation.
    """
    if registration.handler is not None:
        refuse_async(registration.handler, "@action handler")
    form_class = registration.form_class
    if form_class is None:
        return
    if not isinstance(form_class, type):
        refuse_async(form_class, "@action form_class factory")
        return
    if getattr(form_class, "_hooks_refused", False):
        return
    for hook in _PLAIN_FORM_HOOKS:
        method = getattr(form_class, hook, None)
        if callable(method):
            refuse_async(method, f"{form_class.__name__} hook")


class FormActionManager(BackendListManager[FormActionBackend]):
    """Holds one or more backends and yields their URL patterns.

    It records every declared action, so backends rebuilt from settings get them all.
    """

    def __init__(self, backends: "list[FormActionBackend] | None" = None) -> None:
        """Initialise with explicit backends or defer loading to settings."""
        self._version = SERIALS.draw()
        self._served: list[URLPattern] | None = None
        self._declared: dict[DeclarationKey, ActionRegistration] = {}
        self._entries: list[dict[str, Any]] | None = None
        super().__init__(backends)

    @property
    def version(self) -> int:
        """Cache token for the lazy urlpatterns concat, moved by every registration.

        Direct backend registrations are not tracked and the token is process-wide.
        """
        return self._version

    def _bump(self) -> None:
        self._version = SERIALS.draw()

    def _changed(self) -> None:
        """Move `version` and drop the URL caches once the served routes moved."""
        self._bump()
        self._drop_moved_routes()

    def _drop_moved_routes(self) -> None:
        """Clear the URL caches when the routes differ from the ones a resolver holds.

        A registration that leaves every route as it was keeps the built resolvers.
        """
        served = self._served
        if served is None or _HELD.get():
            return
        if _routes(served) != _routes(self._patterns()):
            self._served = None
            clear_url_caches()

    @contextmanager
    def holding_routes(self) -> "Iterator[None]":
        """Check the routes once the block ends, for a resolver populating inside it.

        The resolver reads the routes after its page modules register their actions.
        """
        token = _HELD.set(True)
        try:
            yield
        finally:
            _HELD.reset(token)
        self._drop_moved_routes()

    def _patterns(self) -> "list[URLPattern]":
        """Return the patterns of the loaded backends, in backend order."""
        return [
            pattern for backend in self._backends for pattern in backend.generate_urls()
        ]

    @override
    def __repr__(self) -> str:
        """Return a debug representation showing the number of backends."""
        return f"<{self.__class__.__name__} backends={len(self._backends)}>"

    def __iter__(self) -> "Iterator[URLPattern]":
        """Return the patterns of each backend, kept as the routes a resolver holds."""
        self._ensure_backends()
        patterns = self._served = self._patterns()
        return iter(patterns)

    @override
    def reload(self) -> None:
        """Rebuild the backends from the current `NEXT_FRAMEWORK` settings.

        Every declared action registers again on the new first backend, in its order.
        """
        configs = self._entries = backend_entries("FORM_ACTION_BACKENDS")
        self._bump()
        # No default, an entry without BACKEND is a `next.forms.E014` misconfiguration.
        backends = load_backends(
            configs, base=FormActionBackend, signal=form_backend_loaded
        )
        self._backends = backends
        if backends:
            for registration in self._declared.values():
                backends[0].register_action(registration)
        # An empty load is a broken config, so the next access rereads settings.
        self._mark_loaded(retry_when_empty=bool(configs))
        self._drop_moved_routes()

    def reset(self) -> None:
        """Drop the backends once their `FORM_ACTION_BACKENDS` entries changed.

        A rebuild replays every declared action and clears the URL caches.
        """
        if not (self._loaded and self._holds_entries()):
            self._drop()

    def _holds_entries(self) -> bool:
        """Return whether the settings name the loaded entries, false when unreadable.

        An unreadable config raises out of the next load, never out of a settings move.
        """
        try:
            entries = backend_entries("FORM_ACTION_BACKENDS")
        except ImproperlyConfigured:
            return False
        return entries == self._entries

    def _drop(self) -> None:
        """Drop the backends, rebuilt from settings with every declared action later.

        A resolver built on the dropped routes would dispatch to the dropped backends.
        """
        with self._lock:
            self._backends = []
            self._loaded = False
            self._bump()
            if self._served is not None:
                self._served = None
                clear_url_caches()

    def _require_backends(self) -> None:
        """Load the backends and refuse a lookup that has none to consult."""
        self._ensure_backends()
        if not self._backends:
            raise ImproperlyConfigured(self._no_backends_message())

    def _first_backend(self) -> "FormActionBackend":
        """Return the first backend or raise when none are configured."""
        self._require_backends()
        return self._backends[0]

    def _no_backends_message(self) -> str:
        """Tell an unconfigured family apart from one whose entries all failed."""
        attempted = len(backend_entries("FORM_ACTION_BACKENDS"))
        if attempted:
            return (
                f"None of the {attempted} entries in "
                "NEXT_FRAMEWORK['FORM_ACTION_BACKENDS'] could be loaded. The "
                "next.backends logger names why each one was skipped."
            )
        return (
            "No form action backends configured. Add at least one entry to "
            "NEXT_FRAMEWORK['FORM_ACTION_BACKENDS']."
        )

    def register_action(self, registration: "ActionRegistration") -> None:
        """Refuse async callables, then forward registration to the first backend."""
        _refuse_async_registration(registration)
        self._first_backend().register_action(registration)
        key = (registration.file_path, registration.scope, registration.name)
        self._declared[key] = registration
        self._changed()

    def clear_registries(self) -> None:
        """Clear the action storage of every backend and the declarations. For tests."""
        for backend in self._backends:
            backend.clear_registry()
        self._declared = {}
        self._changed()

    def snapshot_actions(self) -> ActionsSnapshot:
        """Capture the declared actions and the token of every loaded backend."""
        self._ensure_backends()
        return ActionsSnapshot(
            declared=tuple(self._declared.items()),
            tokens=tuple((backend, backend.snapshot()) for backend in self._backends),
        )

    def restore_actions(self, snapshot: ActionsSnapshot) -> None:
        """Put the captured actions back, moving `version` as a registration does.

        Backends rebuilt since the snapshot are dropped and replay the restored ones.
        """
        self._declared = dict(snapshot.declared)
        if self._holds(snapshot.tokens):
            for backend, state in snapshot.tokens:
                backend.restore(state)
        else:
            self._drop()
        self._changed()

    def _holds(self, tokens: tuple[tuple[FormActionBackend, object], ...]) -> bool:
        """Return whether the loaded backends are the ones that minted `tokens`."""
        held = self._backends
        return (
            self._loaded
            and len(held) == len(tokens)
            and all(
                minted is backend
                for (minted, _state), backend in zip(tokens, held, strict=True)
            )
        )

    def get_action_url(self, action_name: str, *, page_path: str | None = None) -> str:
        """Return the reverse URL from the first backend that knows `action_name`.

        The refusal is composed here, so it never depends on the backend count.
        """
        self._require_backends()
        backends = self._backends
        if len(backends) == 1:
            return backends[0].get_action_url(action_name, page_path=page_path)
        registry_empty = True
        for backend in backends:
            try:
                return backend.get_action_url(action_name, page_path=page_path)
            except FormActionNotFoundError as exc:
                if not exc.registry_empty:
                    registry_empty = False
        raise FormActionNotFoundError(
            name=action_name,
            page_path=page_path,
            candidates=lambda: [
                meta.name for backend in backends for meta in backend.iter_actions()
            ],
            registry_empty=registry_empty,
            declared_in=lambda: declaring_files(backends, action_name),
        )

    def get_action_meta(
        self, action_name: str, *, page_path: str | None = None
    ) -> "ActionMeta | None":
        """Return the action meta from the first backend that knows the name."""
        self._require_backends()
        for backend in self._backends:
            meta = backend.get_meta(action_name, page_path)
            if meta is not None:
                return meta
        return None

    def require_action_meta(
        self, action_name: str, *, page_path: str | None = None
    ) -> "ActionMeta":
        """Return the action meta or raise with close matches when none exists."""
        meta = self.get_action_meta(action_name, page_path=page_path)
        if meta is not None:
            return meta
        known = {
            registered.name
            for backend in self.backends
            for registered in backend.iter_actions()
        }
        raise FormActionNotFoundError(
            name=action_name,
            page_path=page_path,
            candidates=tuple(known),
            registry_empty=not known,
            declared_in=lambda: declaring_files(self.backends, action_name),
        )

    @property
    def backends(self) -> "tuple[FormActionBackend, ...]":
        """Return the configured backends in consultation order."""
        self._ensure_backends()
        return tuple(self._backends)

    @property
    def default_backend(self) -> "FormActionBackend":
        """Return the first configured backend."""
        return self._first_backend()


form_action_manager = FormActionManager()

FRAMEWORK.attach(form_action_manager.reset)


def resolve_component_anchor(
    action_name: str, component_path: str
) -> "ActionMeta | None":
    """Return the action meta registered exactly under the component anchor.

    An exact hit carries page scope, unlike the shared fallback of a scoped lookup.
    """
    meta = form_action_manager.get_action_meta(action_name, page_path=component_path)
    if meta is not None and meta.scope == "page":
        return meta
    return None


def resolve_page_anchor(
    action_name: str, page_path: str
) -> "tuple[str, ActionMeta | None]":
    """Return the anchor a page template looks an action up under, with its exact meta.

    An intercept page reaches the actions of its target before the shared registry.
    """
    rule = intercepts.rule_for(page_path)
    if rule is None:
        return page_path, None
    for anchor in (page_path, str(rule.target_file)):
        meta = resolve_component_anchor(action_name, anchor)
        if meta is not None:
            return anchor, meta
    return page_path, None


def build_form_namespace_for_action(
    action_name: str, request: "HttpRequest", page_path: str | None = None
) -> types.SimpleNamespace | None:
    """Build the form namespace used by the form template tag."""
    meta = form_action_manager.get_action_meta(action_name, page_path=page_path)
    if meta is None:
        return None
    return build_form_namespace_from_meta(meta, request)


def build_form_namespace_from_meta(
    meta: "ActionMeta", request: "HttpRequest", dep_cache: dict[str, Any] | None = None
) -> types.SimpleNamespace | None:
    """Build the form namespace for already-resolved action meta."""
    wizard_class = meta.wizard_class
    if wizard_class is not None:
        url_kwargs = url_kwargs_for_request(request)
        wizard = wizard_class(request=request, url_kwargs=url_kwargs)
        return wizard.template_namespace()
    fc = meta.form_class
    if fc is None:
        return None
    return form_action_context_callable(fc, meta.name)(request, dep_cache)


__all__ = [
    "FormActionManager",
    "build_form_namespace_for_action",
    "form_action_manager",
    "resolve_component_anchor",
    "resolve_page_anchor",
]
