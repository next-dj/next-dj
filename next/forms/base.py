"""Base form classes and auto-registration machinery for next.forms."""

import os
import re
import sys
import warnings
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Final, Protocol, cast, override

from django import forms as django_forms
from django.conf import settings
from django.core.exceptions import FieldDoesNotExist
from django.db.models import Model
from django.forms.forms import BaseForm as DjangoBaseForm, DeclarativeFieldsMetaclass
from django.forms.models import (
    BaseModelForm as DjangoBaseModelForm,
    ModelFormMetaclass,
    modelform_factory,
)
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBase,
    HttpResponseRedirect,
)

from next.caches import pure_cache
from next.conf import next_framework_settings
from next.conf.shapes import EMPTY
from next.deps import render_dep_cache
from next.deps.objects import (
    SCOPE_DEPENDENCY,
    scoped_query,
    scoped_row,
    unscoped_reason,
)
from next.deps.resolver import current_resolver
from next.introspect import (
    ModuleLoad,
    class_address,
    class_file,
    current_load,
    refuse_async,
)
from next.transactions import AtomicOverride

from .backends import ActionRegistration
from .build import initial_form_kwargs, resolve_and_call
from .guards import meta_policy
from .manager import form_action_manager
from .origin import redirect_back, url_kwargs_for_request
from .registration import checked_atomic, registration_diagnostics
from .transport import Transport, checked_transport
from .uid import resolved_path


if TYPE_CHECKING:
    _DjangoModelForm = DjangoBaseModelForm[Model]
else:
    _DjangoModelForm = DjangoBaseModelForm


def _root_prefix(root: str) -> str:
    """Return the root with one trailing separator so prefix tests respect segments."""
    return root if root.endswith(os.sep) else root + os.sep


_ANCHOR_FILE_NAMES: frozenset[str] = frozenset({"page.py", "component.py"})
_SELF_REGISTERED_ATTR: Final[str] = "__next_registered__"
_PROGRAM_MODULE: Final[str] = "__main__"

# HttpResponseRedirect subclasses HttpResponse, so a login redirect needs no arm.
type PermissionOutcome = bool | HttpResponse | None

type ActionAnswer = HttpResponseBase | str | Model | None
"""What an action, `on_valid` and `on_invalid` may return, as the dispatcher reads it.

A string is the body, a model leads to its `get_absolute_url()`, `None` to the page.
"""


_ACRONYM_BOUNDARY_RE: Final[re.Pattern[str]] = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CASE_BOUNDARY_RE: Final[re.Pattern[str]] = re.compile(r"([a-z\d])([A-Z])")


def to_snake_case(name: str) -> str:
    s1 = _ACRONYM_BOUNDARY_RE.sub(r"\1_\2", name)
    return _CASE_BOUNDARY_RE.sub(r"\1_\2", s1).lower()


def compute_scope(file_path: str) -> str:
    """Return 'page' if file_path names an anchor file, otherwise 'shared'."""
    configured = next_framework_settings.FORM_ANCHOR_FILES
    anchor_names = (
        frozenset(configured) if configured is not None else _ANCHOR_FILE_NAMES
    )
    # The tail after the last separator equals PurePath.name for a resolved path.
    name = resolved_path(file_path).rpartition(os.sep)[2]
    return "page" if name in anchor_names else "shared"


def _record_invalid_meta_scope(cls: type, bad_value: object) -> None:
    """Append a (qualname, bad_scope) entry for the `next.forms.E005` check."""
    registration_diagnostics.invalid_meta_scope.append(
        (cls.__qualname__, str(bad_value))
    )


def _instance_from_url_db_fields(spec: object) -> list[str]:
    """Return the model lookup field names named by an instance_from_url spec."""
    if isinstance(spec, str):
        return [spec]
    if isinstance(spec, dict):
        return [str(v) for v in spec.values()]
    return []


def _instance_lookup_from_spec(
    spec: object, url_kwargs: dict[str, object]
) -> dict[str, object] | None:
    """Build a `Model.objects.get` lookup from the spec, or None on a missing kwarg."""
    if isinstance(spec, str):
        value = url_kwargs.get(spec)
        if value is None:
            return None
        return {spec: value}
    if isinstance(spec, dict):
        lookup: dict[str, object] = {}
        for url_kwarg_name, db_field in spec.items():
            value = url_kwargs.get(url_kwarg_name)
            if value is None:
                return None
            lookup[str(db_field)] = value
        return lookup
    return None


def _validate_instance_from_url(cls: type, *, is_model_form: bool) -> None:
    """Record `instance_from_url` problems (`next.forms.E006`, `next.forms.E007`)."""
    meta = getattr(cls, "Meta", None)
    spec = getattr(meta, "instance_from_url", None)
    if not spec:
        return
    if not is_model_form:
        registration_diagnostics.instance_from_url_on_non_model_form.append(
            cls.__qualname__
        )
        return
    model = getattr(meta, "model", None)
    if model is None:
        return
    for db_field in _instance_from_url_db_fields(spec):
        if db_field == "pk":
            continue
        try:
            model._meta.get_field(db_field.split("__")[0])
        except FieldDoesNotExist:
            registration_diagnostics.instance_from_url_unknown_field.append(
                (cls.__qualname__, model._meta.label, db_field)
            )


def unscoped_lookup(model: type[Model]) -> str | None:
    """Return why an `instance_from_url` row of `model` cannot load scoped, else None.

    The lookup reads through `visible_to(scope)` as a `DObject` does, never unscoped.
    """
    if scoped_query(model) is None:
        return unscoped_reason(model)
    if current_resolver().get_dependency(SCOPE_DEPENDENCY) is None:
        return (
            f"{model._meta.label}._default_manager.visible_to(scope), and nothing "
            f'registers the "{SCOPE_DEPENDENCY}" dependency. Register it in the '
            "deps.py of an app with "
            f'@current_resolver().dependency("{SCOPE_DEPENDENCY}").'
        )
    return None


def declares_abstract(cls: type) -> bool:
    """Return True when the own `Meta` of cls sets `abstract`, never an inherited one.

    Every other `Meta` key is inherited, so `abstract` alone ends at its own class.
    """
    meta = cls.__dict__.get("Meta")
    return bool(getattr(meta, "__dict__", {}).get("abstract", False))


@pure_cache()
def _builder_module(meta: type) -> str | None:
    """Return the module of the metaclass code that ran `type.__new__` for `meta`.

    A class built without its own `__module__` takes the module of that code.
    """
    mro = meta.__mro__
    builders = [klass for klass in mro[: mro.index(type)] if "__new__" in vars(klass)]
    return builders[-1].__module__ if builders else None


def _built_from_abstract(cls: type) -> bool:
    """Return whether `modelform_factory` built `cls` over an abstract project form.

    `modelformset_factory` builds its rows so, whose action would lack its guard. The
    `Meta` the factory makes names the module of the factory.
    """
    meta = vars(cls).get("Meta")
    return getattr(meta, "__module__", None) == modelform_factory.__module__ and any(
        (declares_abstract(base) and base.__module__ != __name__)
        or _built_from_abstract(base)
        for base in cls.__bases__
    )


def _module_file_of(cls: type) -> str | None:
    """Return the file of the module that declared cls, or None when no module did.

    Neither the program module nor the module of a metaclass declares a form of the app.
    """
    if cls.__module__ in (_PROGRAM_MODULE, _builder_module(type(cls))):
        return None
    return class_file(cls)


def _register_owned[C: type](
    cls: C, file_path: str | None, register: Callable[[C, str], None]
) -> None:
    """Call `register` with cls and its owning file, or warn that cls serves none."""
    if file_path is not None:
        register(cls, file_path)
        return
    warnings.warn(
        f"Class {cls.__qualname__!r} of module {cls.__module__!r} serves no "
        "action, since no module file declares it. Write it as a class statement at "
        "the top of a module, or build it while a page.py or component.py loads.",
        RuntimeWarning,
        stacklevel=1,
    )


def _held_by_module(cls: type) -> bool:
    """Return whether the module cls names holds it under its qualified name."""
    target: object = sys.modules.get(cls.__module__)
    for part in cls.__qualname__.split("."):
        target = getattr(target, part, None)
    return target is cls


def _built_file_of(cls: type, load: ModuleLoad) -> str | None:
    """Return the owner of a class another module built while `load` ran.

    A module holding it declared it, and anything else was built for the loading file.
    """
    return _module_file_of(cls) if _held_by_module(cls) else str(load.file)


def when_owned[C: type](cls: C, register: Callable[[C, str], None]) -> None:
    """Call `register` with cls and the file that owns it, unless cls is abstract.

    A class another module builds during a load waits for the end of that load.
    """
    if declares_abstract(cls):
        return
    load = current_load()
    if load is None:
        _register_owned(cls, _module_file_of(cls), register)
    elif load.declares(cls):
        register(cls, str(load.file))
    else:
        load.defer(
            cls, lambda: _register_owned(cls, _built_file_of(cls, load), register)
        )


def outside_base_dir(file_path: str) -> bool:
    """Return whether `file_path` lies outside the `BASE_DIR` the project sets."""
    base = getattr(settings, "BASE_DIR", None)
    if base is None:
        return False
    resolved = resolved_path(file_path)
    base_root = resolved_path(str(base))
    return resolved != base_root and not resolved.startswith(_root_prefix(base_root))


def registration_gate(cls: type, file_path: str) -> tuple[str, str, str] | None:
    """Run the shared registration policy, returning (scope, name, file_path)."""
    if outside_base_dir(file_path):
        registration_diagnostics.outside_base_dir.append((cls.__qualname__, file_path))
        return None

    meta_scope = getattr(getattr(cls, "Meta", None), "scope", None)
    if meta_scope is not None and meta_scope not in ("page", "shared"):
        _record_invalid_meta_scope(cls, meta_scope)
        return None

    scope = meta_scope if meta_scope is not None else compute_scope(file_path)
    return scope, to_snake_case(cls.__name__), resolved_path(file_path)


def meta_value(cls: object, name: str, default: object = None) -> object:
    """Return what the `Meta` of `cls` states under `name`, inherited with the class."""
    return getattr(getattr(cls, "Meta", None), name, default)


@dataclass(frozen=True, slots=True)
class ActionOptions:
    """How an action runs, as its options or the `Meta` of its form state it."""

    requires_runtime: bool
    repeatable: bool
    transport: Transport
    atomic: AtomicOverride | None


def action_options(
    cls: object, options: Mapping[str, object] = EMPTY, owner: str = ""
) -> ActionOptions:
    """Return how an action of the form `cls` runs, an option of `owner` over `Meta`.

    A factory in place of `cls` states nothing, as only a request builds its class. A
    value outside its shape is recorded for the checks and reads as the default.
    """
    form = cls if isinstance(cls, type) else None

    def stated(name: str, default: object) -> tuple[object, str]:
        if form is None or name in options:
            return options.get(name, default), owner
        return meta_value(form, name, default), f"Meta.{name} of {form.__qualname__!r}"

    return ActionOptions(
        requires_runtime=bool(stated("requires_runtime", default=False)[0]),
        repeatable=bool(stated("repeatable", default=False)[0]),
        transport=checked_transport(*stated("transport", "http")),
        atomic=checked_atomic(*stated("atomic", None)),
    )


def _declared_success_url(cls: type) -> str | None:
    """Return the evaluated Meta.success_url, or None when undeclared."""
    value = meta_value(cls, "success_url")
    if value is None:
        return None
    if callable(value):
        value = value()
    return str(value)


def format_success_message(cls: type, cleaned_data: dict[str, Any]) -> str:
    """Interpolate Meta.success_message over cleaned_data, empty when undeclared."""
    template = meta_value(cls, "success_message")
    return str(template) % cleaned_data if template else ""


def is_self_registered(cls: type) -> bool:
    """Return True when auto-registration stamped this exact class.

    A class still waiting for the end of its load is settled first.
    """
    load = current_load()
    if load is not None:
        load.settle(cls)
    # Own-dict on purpose, a subclass of a registered base must not inherit the marker.
    return _SELF_REGISTERED_ATTR in cls.__dict__


def _auto_register_form_class(cls: type) -> None:
    """Register a form subclass once a file owns it, or note an abstract one."""
    if declares_abstract(cls):
        registration_diagnostics.abstract_forms[class_address(cls)] = cls
    elif not _built_from_abstract(cls):
        when_owned(cls, _register_form_class)


def _register_form_class(cls: type, file_path: str) -> None:
    """Register a form class as the action of the file that owns it."""
    gate = registration_gate(cls, file_path)
    if gate is None:
        return
    setattr(cls, _SELF_REGISTERED_ATTR, True)
    scope, name, file_path = gate
    guard, public = meta_policy(cls)
    runs = action_options(cls)
    form_action_manager.register_action(
        ActionRegistration(
            name=name,
            file_path=file_path,
            scope=scope,
            form_class=cls,
            guard=guard,
            public=public,
            requires_runtime=runs.requires_runtime,
            repeatable=runs.repeatable,
            transport=runs.transport,
            atomic=runs.atomic,
        )
    )


def _hook_func(method: object) -> object:
    """Return a classmethod's underlying function, or the method itself."""
    return getattr(method, "__func__", method)


def stamp_hook_flag(base_hook: object, override_hook: object) -> bool:
    """Return True when a subclass overrides the base hook, by __func__ identity."""
    return _hook_func(override_hook) is not _hook_func(base_hook)


def refuse_async_hooks(cls: type, hooks: tuple[str, ...]) -> None:
    """Refuse every hook among `hooks` that `cls` declares as `async def`."""
    for hook in hooks:
        refuse_async(getattr(cls, hook), f"{cls.__name__} hook")


FORM_HOOKS: Final = (
    "check_permissions",
    "has_object_permission",
    "get_form_kwargs",
    "get_initial",
    "get_success_message",
    "on_valid",
    "on_invalid",
)
"""Hooks both form bases declare, each refused at class creation when async."""


class _PermissionHooks:
    """Opt-in DI-resolved permission gates layered over the static ActionGuard.

    The presence flag spares the dispatcher a resolver call for an undeclared hook.
    """

    _has_check_permissions: bool = False
    _has_object_permission: bool = False

    @override
    def __init_subclass__(cls, **kwargs: object) -> None:
        """Stamp the per-subclass hook-presence flags via __func__ identity."""
        super().__init_subclass__(**kwargs)
        cls._has_check_permissions = stamp_hook_flag(
            _PermissionHooks.check_permissions, cls.check_permissions
        )
        cls._has_object_permission = stamp_hook_flag(
            _PermissionHooks.has_object_permission, cls.has_object_permission
        )

    @classmethod
    def check_permissions(cls) -> PermissionOutcome:
        """View-level gate, DI-resolved like get_initial. None or True allows."""
        return None

    def has_object_permission(self) -> PermissionOutcome:
        """Object-level gate after binding, DI-resolved. None or True allows."""
        return None


class _InvalidHook:
    """Opt-in DI-resolved answer to an invalid submission, shared by both form bases.

    The presence flag spares the dispatcher a resolver call for an undeclared hook.
    """

    _has_on_invalid: bool = False

    @override
    def __init_subclass__(cls, **kwargs: object) -> None:
        """Stamp the per-subclass hook-presence flag via __func__ identity."""
        super().__init_subclass__(**kwargs)
        cls._has_on_invalid = stamp_hook_flag(_InvalidHook.on_invalid, cls.on_invalid)

    if TYPE_CHECKING:
        # An override names what it reads, so a type checker takes any parameters.
        on_invalid: Callable[..., ActionAnswer]
    else:

        def on_invalid(self) -> ActionAnswer:
            """Answer a failed submission, `None` leaving it to the response shaper.

            It runs after the transaction closed, so its writes stand on their own.
            """
            return None


class _InitialSource(Protocol):
    """A form class exposing the DI-resolved `get_initial` classmethod."""

    @classmethod
    def get_initial(cls) -> object: ...


class FormKwargsHook:
    """Opt-in DI-resolved constructor kwargs hook shared by both form bases.

    The presence flag keeps a form without the override on the `get_initial` path.
    """

    _has_get_form_kwargs: bool = False

    @override
    def __init_subclass__(cls, **kwargs: object) -> None:
        """Stamp the per-subclass hook-presence flag via __func__ identity."""
        super().__init_subclass__(**kwargs)
        cls._has_get_form_kwargs = stamp_hook_flag(
            FormKwargsHook.get_form_kwargs, cls.get_form_kwargs
        )

    @classmethod
    def get_form_kwargs(cls, request: HttpRequest) -> dict[str, Any]:
        """Return the constructor kwargs, data and files aside, built from get_initial.

        It resolves `get_initial` in the cache its caller hangs on the request.
        """
        initial_data = resolve_and_call(
            cast("type[_InitialSource]", cls).get_initial,
            request,
            url_kwargs_for_request(request),
            deps=(render_dep_cache(request), []),
        )
        return initial_form_kwargs(cls, initial_data)


class BaseForm(FormKwargsHook, _PermissionHooks, _InvalidHook, DjangoBaseForm):
    """Custom `BaseForm` extended with `get_initial`, `on_valid` and `on_invalid`."""

    _hooks_refused: ClassVar[bool] = True
    """Whether the class refused its async hooks, so registration skips them."""

    @override
    def __init_subclass__(cls, **kwargs: object) -> None:
        """Register subclass in form_action_manager automatically."""
        super().__init_subclass__(**kwargs)
        refuse_async_hooks(cls, FORM_HOOKS)
        _auto_register_form_class(cls)
        _validate_instance_from_url(cls, is_model_form=False)

    @classmethod
    def get_initial(cls) -> dict[str, Any]:
        """Return initial data for this form."""
        return {}

    def get_success_message(self, cleaned_data: dict[str, Any]) -> str:
        """Return the flash message for a valid submission, empty string for none."""
        return format_success_message(type(self), cleaned_data)

    def on_valid(self, request: HttpRequest) -> ActionAnswer:
        """Redirect to Meta.success_url when declared, otherwise to the return page."""
        url = _declared_success_url(type(self))
        if url is not None:
            return HttpResponseRedirect(url)
        return redirect_back(request)


class BaseModelForm(FormKwargsHook, _PermissionHooks, _InvalidHook, _DjangoModelForm):
    """Custom `BaseModelForm` with `get_initial`, `on_valid` and `on_invalid`."""

    _hooks_refused: ClassVar[bool] = True
    """Whether the class refused its async hooks, so registration skips them."""

    @override
    def __init_subclass__(cls, **kwargs: object) -> None:
        """Register subclass in form_action_manager automatically."""
        super().__init_subclass__(**kwargs)
        refuse_async_hooks(cls, FORM_HOOKS)
        _auto_register_form_class(cls)
        _validate_instance_from_url(cls, is_model_form=True)

    @classmethod
    def get_initial(
        cls, request: HttpRequest | None = None, **url_kwargs: object
    ) -> dict[str, Any] | Model:
        """Return the instance `Meta.instance_from_url` names, else an empty dict.

        A URL that captures no such kwarg is a 404, so the form never runs as a create.
        """
        spec = meta_value(cls, "instance_from_url")
        if not spec:
            return {}
        lookup = _instance_lookup_from_spec(spec, url_kwargs)
        if lookup is None:
            msg = (
                f"{cls.__qualname__} edits the row its Meta.instance_from_url names, "
                "and this URL captures none."
            )
            raise Http404(msg)
        model: type[Model] = cls._meta.model
        gap = unscoped_lookup(model)
        if gap is not None:
            msg = (
                f"{cls.__qualname__} loads the row its Meta.instance_from_url names "
                f"through {gap}"
            )
            raise TypeError(msg)
        return scoped_row(model, lookup, request)

    def get_success_message(self, cleaned_data: dict[str, Any]) -> str:
        """Return the flash message for a valid submission, empty string for none."""
        return format_success_message(type(self), cleaned_data)

    def on_valid(self, request: HttpRequest) -> ActionAnswer:
        """Save this model form, then follow Meta.success_url or the return page."""
        self.save()
        url = _declared_success_url(type(self))
        if url is not None:
            return HttpResponseRedirect(url)
        return redirect_back(request)


class Form(BaseForm, metaclass=DeclarativeFieldsMetaclass):
    """A collection of fields with `get_initial` and `on_valid` support."""

    class Meta:
        """Options of the base, which serves no action itself."""

        abstract = True


class ModelForm(BaseModelForm, metaclass=ModelFormMetaclass):
    """Form for editing a model instance with `get_initial` and `on_valid` support."""

    class Meta:
        """Options of the base, which serves no action itself."""

        abstract = True


CharField = django_forms.CharField
EmailField = django_forms.EmailField
IntegerField = django_forms.IntegerField
BooleanField = django_forms.BooleanField
ChoiceField = django_forms.ChoiceField
TypedChoiceField = django_forms.TypedChoiceField
MultipleChoiceField = django_forms.MultipleChoiceField
ModelChoiceField = django_forms.ModelChoiceField
ModelMultipleChoiceField = django_forms.ModelMultipleChoiceField
DateField = django_forms.DateField
DateTimeField = django_forms.DateTimeField
TimeField = django_forms.TimeField
DurationField = django_forms.DurationField
DecimalField = django_forms.DecimalField
FloatField = django_forms.FloatField
URLField = django_forms.URLField
SlugField = django_forms.SlugField
UUIDField = django_forms.UUIDField
JSONField = django_forms.JSONField
RegexField = django_forms.RegexField
FileField = django_forms.FileField
ImageField = django_forms.ImageField
ValidationError = django_forms.ValidationError
PasswordInput = django_forms.PasswordInput
TextInput = django_forms.TextInput
Textarea = django_forms.Textarea
Select = django_forms.Select
RadioSelect = django_forms.RadioSelect
CheckboxInput = django_forms.CheckboxInput
CheckboxSelectMultiple = django_forms.CheckboxSelectMultiple
SelectMultiple = django_forms.SelectMultiple
DateInput = django_forms.DateInput
DateTimeInput = django_forms.DateTimeInput
TimeInput = django_forms.TimeInput
NumberInput = django_forms.NumberInput
EmailInput = django_forms.EmailInput
URLInput = django_forms.URLInput
HiddenInput = django_forms.HiddenInput
FileInput = django_forms.FileInput
ClearableFileInput = django_forms.ClearableFileInput
Widget = django_forms.Widget


__all__ = [
    "BaseForm",
    "BaseModelForm",
    "BooleanField",
    "CharField",
    "CheckboxInput",
    "CheckboxSelectMultiple",
    "ChoiceField",
    "ClearableFileInput",
    "DateField",
    "DateInput",
    "DateTimeField",
    "DateTimeInput",
    "DecimalField",
    "DurationField",
    "EmailField",
    "EmailInput",
    "FileField",
    "FileInput",
    "FloatField",
    "Form",
    "HiddenInput",
    "ImageField",
    "IntegerField",
    "JSONField",
    "ModelChoiceField",
    "ModelForm",
    "ModelMultipleChoiceField",
    "MultipleChoiceField",
    "NumberInput",
    "PasswordInput",
    "PermissionOutcome",
    "RadioSelect",
    "RegexField",
    "Select",
    "SelectMultiple",
    "SlugField",
    "TextInput",
    "Textarea",
    "TimeField",
    "TimeInput",
    "TypedChoiceField",
    "URLField",
    "URLInput",
    "UUIDField",
    "ValidationError",
    "Widget",
]
