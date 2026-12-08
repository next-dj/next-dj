"""Declarative multi-step form wizard with a pluggable draft-storage backend."""

import datetime as dt
import hashlib
import types
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar, Final, TypeGuard, cast, override
from uuid import UUID

from django.apps import apps
from django.conf import settings
from django.core.cache import caches
from django.core.exceptions import ImproperlyConfigured
from django.db.models import Model
from django.http import HttpRequest, HttpResponseBase
from django.utils.encoding import escape_uri_path

from next.backends import SingleBackendManager
from next.caches import FRAMEWORK
from next.conf.shapes import EMPTY, Section, Shape, enforce, pick, require, text
from next.requests import next_of

from .backends import ActionRegistration, scope_key_for
from .base import (
    PermissionOutcome,
    _format_success_message,
    _meta_atomic,
    _meta_guard,
    _meta_public,
    _meta_requires_runtime,
    _meta_transport,
    _refuse_async_hooks,
    _registration_gate,
    _stamp_hook_flag,
    _to_snake_case,
    _when_owned,
)
from .errors import UnstorableWizardValueError
from .manager import form_action_manager
from .registration import registration_diagnostics
from .signals import wizard_backend_loaded


if TYPE_CHECKING:
    from django.core.cache.backends.base import BaseCache
    from django.forms import Form as DjangoForm


_FORM_WIZARD_BACKEND_KEY: Final[str] = "FORM_WIZARD_BACKEND"

type _JSONValue = (
    bool | int | float | str | list[_JSONValue] | dict[str, _JSONValue] | None
)


def _request_load_memo(request: "HttpRequest") -> dict[str, dict[str, Any]]:
    """Return the request-scoped `{storage_id: loaded steps}` memo, creating it."""
    namespace = next_of(request)
    memo = namespace.wizard_loads
    if memo is None:
        memo = namespace.wizard_loads = {}
    return memo


def _ensure_session_key(request: "HttpRequest", *, create: bool) -> str:
    """Return the request session key, optionally creating a session for it."""
    session = getattr(request, "session", None)
    if session is None:
        return ""
    if session.session_key is None:
        if not create:
            return ""
        session.create()
    return cast("str", session.session_key)


class FormWizardBackend(ABC):
    """Persists FormWizard step drafts between requests, keyed by storage id."""

    @abstractmethod
    def load(self, request: "HttpRequest", storage_id: str) -> dict[str, Any]:
        """Return the `{step: cleaned_data}` mapping in step-save order."""

    @abstractmethod
    def save_step(
        self, request: "HttpRequest", storage_id: str, step: str, data: dict[str, Any]
    ) -> None:
        """Persist cleaned data for a single step.

        The write-through cache assumes a later `load` round-trips `data` verbatim.
        """

    @abstractmethod
    def clear(self, request: "HttpRequest", storage_id: str) -> None:
        """Drop every stored step for the wizard."""


def usable_options(value: object) -> TypeGuard[Mapping[str, object]]:
    """Whether a wizard backend `OPTIONS` value is a mapping."""
    return isinstance(value, Mapping)


def usable_timeout(value: object) -> TypeGuard[int | None]:
    """Whether a `TIMEOUT` option is whole seconds from 0, or `None` for no expiry."""
    return value is None or (
        isinstance(value, int) and not isinstance(value, bool) and value >= 0
    )


WIZARD_OPTIONS: Final = "NEXT_FRAMEWORK['FORM_WIZARD_BACKEND']['OPTIONS']"
"""Where a report names the `OPTIONS` of the wizard backend."""

CACHE_OPTIONS: Final = Section(
    {
        "CACHE_ALIAS": Shape(text, "a non-empty string"),
        "TIMEOUT": Shape(usable_timeout, "an integer from 0 or None"),
    }
)
"""The `OPTIONS` of `CacheFormWizardBackend`, which its reader and its check share."""

_CACHE_DEFAULTS: Final[Mapping[str, object]] = types.MappingProxyType(
    {"CACHE_ALIAS": "default"}
)


class CacheFormWizardBackend(FormWizardBackend):
    """Stores drafts in the Django cache, namespaced by session and storage id."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        """Read `CACHE_ALIAS` and `TIMEOUT` from `OPTIONS`, refusing a misfit."""
        raw = (config or EMPTY).get("OPTIONS", EMPTY)
        options = require(WIZARD_OPTIONS, raw, usable_options, "a dict")
        enforce(WIZARD_OPTIONS, options, CACHE_OPTIONS)
        self.cache_alias: str = pick(options, "CACHE_ALIAS", text, _CACHE_DEFAULTS)
        self._timeout_option: tuple[int | None] | None = (
            (pick(options, "TIMEOUT", usable_timeout, EMPTY),)
            if "TIMEOUT" in options
            else None
        )

    def _cache(self) -> "BaseCache":
        return caches[self.cache_alias]

    def _timeout(self) -> int | None:
        held = self._timeout_option
        return settings.SESSION_COOKIE_AGE if held is None else held[0]

    def _key(self, session_key: str, storage_id: str) -> str:
        return f"next_wizard:{session_key}:{storage_id}"

    @override
    def load(self, request: "HttpRequest", storage_id: str) -> dict[str, Any]:
        """Return the cached `{step: cleaned_data}` mapping for the visitor."""
        session_key = _ensure_session_key(request, create=False)
        if not session_key:
            return {}
        return dict(self._cache().get(self._key(session_key, storage_id), {}))

    @override
    def save_step(
        self, request: "HttpRequest", storage_id: str, step: str, data: dict[str, Any]
    ) -> None:
        """Persist cleaned data for one step, creating a session when absent."""
        session_key = _ensure_session_key(request, create=True)
        if not session_key:
            msg = (
                "CacheFormWizardBackend requires Django sessions to key stored "
                "steps. Add django.contrib.sessions to INSTALLED_APPS and "
                "SessionMiddleware to MIDDLEWARE, or configure a custom backend "
                "in FORM_WIZARD_BACKEND."
            )
            raise ImproperlyConfigured(msg)
        key = self._key(session_key, storage_id)
        bucket = dict(self._cache().get(key, {}))
        bucket[step] = dict(data)
        self._cache().set(key, bucket, self._timeout())

    @override
    def clear(self, request: "HttpRequest", storage_id: str) -> None:
        """Drop the cached drafts for the visitor."""
        session_key = _ensure_session_key(request, create=False)
        if session_key:
            self._cache().delete(self._key(session_key, storage_id))


_CODEC_KEY: Final[str] = "__next_wizard__"

_SCALAR_ENCODERS: Final[tuple[tuple[type, str, Callable[[Any], str]], ...]] = (
    (dt.datetime, "datetime", dt.datetime.isoformat),
    (dt.date, "date", dt.date.isoformat),
    (dt.time, "time", dt.time.isoformat),
    (Decimal, "decimal", str),
    (UUID, "uuid", str),
)

_SCALAR_DECODERS: Final[dict[str, Callable[[str], object]]] = {
    "datetime": dt.datetime.fromisoformat,
    "date": dt.date.fromisoformat,
    "time": dt.time.fromisoformat,
    "decimal": Decimal,
    "uuid": UUID,
}


def _encode_value(value: object) -> "_JSONValue":
    """Encode one cleaned-data value into a JSON-safe tagged form."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    for scalar_type, tag, encode in _SCALAR_ENCODERS:
        if isinstance(value, scalar_type):
            return {_CODEC_KEY: tag, "value": encode(value)}
    if isinstance(value, Model):
        if value.pk is None:
            raise UnstorableWizardValueError(value)
        return {_CODEC_KEY: "model", "value": [value._meta.label_lower, str(value.pk)]}
    if isinstance(value, (list, tuple)):
        return [_encode_value(item) for item in value]
    if isinstance(value, dict):
        return _encode_mapping(value)
    raise UnstorableWizardValueError(value)


def _encode_mapping(value: dict[Any, Any]) -> "dict[str, _JSONValue]":
    """Encode a mapping, escaping dicts that collide with the codec tag key."""
    encoded: dict[str, _JSONValue] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise UnstorableWizardValueError(key)
        encoded[key] = _encode_value(item)
    if _CODEC_KEY in encoded:
        return {_CODEC_KEY: "mapping", "value": encoded}
    return encoded


def _decode_value(value: object) -> object:
    """Decode one stored session value back into its Python form."""
    if isinstance(value, list):
        return [_decode_value(item) for item in value]
    if not isinstance(value, dict):
        return value
    tag = value.get(_CODEC_KEY)
    if tag is None:
        return {key: _decode_value(item) for key, item in value.items()}
    payload = value["value"]
    if tag == "mapping":
        return {key: _decode_value(item) for key, item in payload.items()}
    if tag == "model":
        label, pk = payload
        model = apps.get_model(label)
        # A draft may outlive its row, so a deleted instance decodes to None.
        return model._default_manager.filter(pk=pk).first()
    return _SCALAR_DECODERS[tag](payload)


class SessionFormWizardBackend(FormWizardBackend):
    """Stores drafts in the request session with a typed value codec."""

    def __init__(self, _config: dict[str, Any] | None = None) -> None:
        """Accept the backend config mapping for factory parity."""

    def _key(self, storage_id: str) -> str:
        return f"_next_wizard:{storage_id}"

    @override
    def load(self, request: "HttpRequest", storage_id: str) -> dict[str, Any]:
        """Return the decoded `{step: cleaned_data}` mapping for the visitor."""
        session = getattr(request, "session", None)
        if session is None:
            return {}
        raw = session.get(self._key(storage_id), {})
        return {step: _decode_value(data) for step, data in raw.items()}

    @override
    def save_step(
        self, request: "HttpRequest", storage_id: str, step: str, data: dict[str, Any]
    ) -> None:
        """Persist encoded cleaned data for one step in the session."""
        session = getattr(request, "session", None)
        if session is None:
            msg = (
                "SessionFormWizardBackend requires Django sessions to store "
                "wizard drafts. Add django.contrib.sessions to INSTALLED_APPS "
                "and SessionMiddleware to MIDDLEWARE, or configure a custom "
                "backend in FORM_WIZARD_BACKEND."
            )
            raise ImproperlyConfigured(msg)
        key = self._key(storage_id)
        bucket = dict(session.get(key, {}))
        bucket[step] = _encode_value(dict(data))
        session[key] = bucket

    @override
    def clear(self, request: "HttpRequest", storage_id: str) -> None:
        """Drop the stored drafts for the visitor."""
        session = getattr(request, "session", None)
        if session is not None:
            session.pop(self._key(storage_id), None)


# The settings key carries its own default path, so no fallback here.
wizard_backend_manager = SingleBackendManager(
    _FORM_WIZARD_BACKEND_KEY, base=FormWizardBackend, signal=wizard_backend_loaded
)


def _replace_step_segment(path: str, current: str, target: str) -> str:
    """Return `path` with the segment naming `current` swapped for `target`."""
    if not path:
        return path
    parts = path.split("/")
    for index in range(len(parts) - 1, -1, -1):
        if parts[index] == current:
            parts[index] = target
            return "/".join(parts)
    for index in range(len(parts) - 1, -1, -1):
        if parts[index]:
            parts[index] = target
            return "/".join(parts)
    return path


def _storage_scope_hash(scope_key: str) -> str:
    """Return a short stable hash of the registration scope key."""
    return hashlib.sha256(scope_key.encode()).hexdigest()[:16]


WIZARD_HOOKS: Final = (
    "check_permissions",
    "get_steps",
    "get_form_kwargs",
    "done",
    "get_success_message",
)
"""Hooks a wizard declares, each refused at class creation when async."""


def _auto_register_wizard_class(cls: "type[FormWizard]") -> None:
    """Register a FormWizard subclass with form_action_manager once a file owns it."""
    _when_owned(cls, _register_wizard_class)


def _register_wizard_class(cls: "type[FormWizard]", file_path: str) -> None:
    """Register a wizard class as the action of the file that owns it."""
    gate = _registration_gate(cls, file_path)
    if gate is None:
        return
    scope, name, file_path = gate
    if not list(getattr(getattr(cls, "Meta", None), "steps", []) or []):
        registration_diagnostics.wizard_without_steps.append(cls.__qualname__)
    cls._storage_scope_key = scope_key_for(file_path, scope)
    form_action_manager.register_action(
        ActionRegistration(
            name=name,
            file_path=file_path,
            scope=scope,
            wizard_class=cls,
            guard=_meta_guard(cls),
            public=_meta_public(cls),
            requires_runtime=_meta_requires_runtime(cls),
            transport=_meta_transport(cls),
            atomic=_meta_atomic(cls),
        )
    )


class FormWizard:
    """Routes a sequence of forms across requests and finalises on the last step."""

    _storage_scope_key: ClassVar[str]
    _has_check_permissions: ClassVar[bool] = False

    class Meta:
        """Default wizard options, overridden on subclasses."""

        steps: ClassVar[list[tuple[str, "type[DjangoForm]"]]] = []
        url_param: str = "step"
        shared_fields: ClassVar[tuple[str, ...]] = ()

    @override
    def __init_subclass__(cls, **kwargs: object) -> None:
        """Register the wizard subclass automatically and stamp the hook flag."""
        super().__init_subclass__(**kwargs)
        _refuse_async_hooks(cls, WIZARD_HOOKS)
        cls._has_check_permissions = _stamp_hook_flag(
            FormWizard.check_permissions, cls.check_permissions
        )
        _auto_register_wizard_class(cls)

    @classmethod
    def check_permissions(cls) -> PermissionOutcome:
        """View-level gate per step POST, DI-resolved. None or True allows."""
        return None

    def __init__(
        self,
        request: "HttpRequest",
        url_kwargs: dict[str, object] | None = None,
        base_path: str | None = None,
    ) -> None:
        """Bind the wizard to a request, its URL kwargs, and a page path."""
        self.request = request
        self.url_kwargs = dict(url_kwargs or {})
        if base_path is not None:
            self.base_path = base_path
        else:
            self.base_path = escape_uri_path(request.path)
        self.wizard_id = _to_snake_case(type(self).__name__)
        # Read the own namespace so a subclass never borrows its ancestor's bucket.
        scope_key = (
            type(self).__dict__.get("_storage_scope_key") or type(self).__module__
        )
        # Each URL a wizard serves, its step aside, keeps a draft of its own.
        bound = sorted(
            (name, str(value))
            for name, value in self.url_kwargs.items()
            if name != self.url_param
        )
        if bound:
            scope_key = f"{scope_key}|{bound!r}"
        self.storage_id = f"{_storage_scope_hash(scope_key)}:{self.wizard_id}"
        self._backend = wizard_backend_manager.get()
        self._loaded: dict[str, Any] | None = None
        self._steps_cache: list[tuple[str, type[DjangoForm]]] | None = None
        self._step_map_cache: dict[str, type[DjangoForm]] | None = None

    @classmethod
    def _meta(cls) -> object:
        return getattr(cls, "Meta", None)

    @classmethod
    def static_steps(cls) -> "list[tuple[str, type[DjangoForm]]]":
        """Return the steps declared on `Meta.steps`, ignoring `get_steps` overrides."""
        return list(getattr(cls._meta(), "steps", []) or [])

    @property
    def url_param(self) -> str:
        """Return the URL kwarg name that carries the current step."""
        return getattr(self._meta(), "url_param", "step")

    def get_steps(self) -> "list[tuple[str, type[DjangoForm]]]":
        """Return the step list. Override for conditional steps."""
        return self.static_steps()

    def get_form_kwargs(self, step: str | None = None) -> dict[str, Any]:
        """Return extra kwargs for the `step` form. Override for cross-step inputs."""
        del step
        return {}

    def _stored_steps(self) -> dict[str, Any]:
        """Return the stored `{step: data}` mapping, loaded once per request.

        The memo on the request lets sibling wizard instances share one backend load.
        """
        if self._loaded is None:
            memo = _request_load_memo(self.request)
            loaded = memo.get(self.storage_id)
            if loaded is None:
                loaded = self._backend.load(self.request, self.storage_id)
                memo[self.storage_id] = loaded
            self._loaded = loaded
        return self._loaded

    def get_all_cleaned_data(self) -> dict[str, Any]:
        """Return the merged cleaned data of every stored step."""
        merged: dict[str, Any] = {}
        for data in self._stored_steps().values():
            merged.update(data)
        return merged

    def get_cleaned_data_for_step(self, step: str) -> dict[str, Any] | None:
        """Return the stored cleaned data for `step`, or None when not stored."""
        data = self._stored_steps().get(step)
        if data is None:
            return None
        return dict(data)

    def completed_steps(self) -> list[str]:
        """Return the names of steps that already have stored data."""
        return list(self._stored_steps())

    def first_incomplete_step(self) -> str | None:
        """Return the first step without stored data, or None when all are stored."""
        completed = set(self._stored_steps())
        for name in self.step_names():
            if name not in completed:
                return name
        return None

    def save_step(self, step: str, data: dict[str, Any]) -> None:
        """Persist cleaned data for one step through the backend.

        A loaded mapping is updated in place, so sibling instances see the write.
        """
        self._backend.save_step(self.request, self.storage_id, step, data)
        stored = self._loaded
        if stored is None:
            stored = _request_load_memo(self.request).get(self.storage_id)
        if stored is not None:
            stored[step] = dict(data)
            self._loaded = stored
        self._invalidate_step_caches()

    def clear_storage(self) -> None:
        """Drop every stored step for this wizard through the backend."""
        self._backend.clear(self.request, self.storage_id)
        _request_load_memo(self.request).pop(self.storage_id, None)
        self._loaded = None
        self._invalidate_step_caches()

    def _invalidate_step_caches(self) -> None:
        """Drop cached steps so `get_steps` re-evaluates against fresh stored data."""
        self._steps_cache = None
        self._step_map_cache = None

    def _resolved_steps(self) -> "list[tuple[str, type[DjangoForm]]]":
        """Return the `get_steps` output, cached until stored data changes."""
        if self._steps_cache is None:
            self._steps_cache = list(self.get_steps())
        return self._steps_cache

    def step_names(self) -> list[str]:
        """Return the ordered step names for this request."""
        return [name for name, _ in self._resolved_steps()]

    def current_step(self) -> str:
        """Return the active step from the URL kwarg, defaulting to the first.

        URL kwargs without the `Meta.url_param` key name another segment and raise.
        """
        names = self.step_names()
        raw = self.url_kwargs.get(self.url_param)
        if raw is not None and str(raw) in names:
            return str(raw)
        if raw is None and self.url_kwargs:
            captured = ", ".join(repr(key) for key in self.url_kwargs)
            msg = (
                f"{type(self).__name__} reads its current step from the "
                f"{self.url_param!r} URL kwarg (Meta.url_param), but the "
                f"request only captured {captured}. Name the route segment "
                f"[{self.url_param}] or point Meta.url_param at the "
                "captured kwarg."
            )
            raise ImproperlyConfigured(msg)
        return names[0] if names else ""

    def is_first(self) -> bool:
        """Return True when the current step is the first step."""
        names = self.step_names()
        return bool(names) and self.current_step() == names[0]

    def is_last(self) -> bool:
        """Return True when the current step is the last step."""
        names = self.step_names()
        return bool(names) and self.current_step() == names[-1]

    def next_step(self, step: str | None = None) -> str | None:
        """Return the step following `step` (or the current step), or None."""
        names = self.step_names()
        target = step or self.current_step()
        if target not in names:
            return None
        index = names.index(target)
        return names[index + 1] if index + 1 < len(names) else None

    def goto(self, step: str) -> str:
        """Return the page URL for `step`, derived from the wizard page path."""
        return _replace_step_segment(self.base_path, self.current_step(), step)

    def step_form_class(self, step: str | None = None) -> "type[DjangoForm] | None":
        """Return the form class registered for `step` (or the current step)."""
        target = step or self.current_step()
        if self._step_map_cache is None:
            self._step_map_cache = dict(self._resolved_steps())
        return self._step_map_cache.get(target)

    def current_form(self) -> "DjangoForm | None":
        """Return an unbound form for the current step, prefilled from storage."""
        step = self.current_step()
        form_class = self.step_form_class(step)
        if form_class is None:
            return None
        kwargs = dict(self.get_form_kwargs(step))
        stored = self._stored_steps().get(step)
        if stored is not None:
            kwargs.setdefault("initial", dict(stored))
        return form_class(**kwargs)

    def template_namespace(self) -> types.SimpleNamespace:
        """Return the `{form, wizard}` namespace consumed by the form tag."""
        return types.SimpleNamespace(form=self.current_form(), wizard=self)

    def get_success_message(self, cleaned_data: dict[str, Any]) -> str:
        """Return the flash message sent after `done`, empty string for none."""
        return _format_success_message(type(self), cleaned_data)

    def done(
        self, request: HttpRequest, cleaned_data: dict[str, Any]
    ) -> HttpResponseBase:
        """Finalise the wizard after the last step. Subclasses must override."""
        msg = f"{type(self).__name__} must implement done(request, cleaned_data)."
        raise NotImplementedError(msg)


FRAMEWORK.attach(wizard_backend_manager.reset)


__all__ = [
    "CACHE_OPTIONS",
    "WIZARD_OPTIONS",
    "CacheFormWizardBackend",
    "FormWizard",
    "FormWizardBackend",
    "SessionFormWizardBackend",
    "usable_options",
    "wizard_backend_manager",
]
