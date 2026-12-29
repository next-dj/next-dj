"""Form actions and helpers for next-dj.

Public `django.forms` names resolve through `next.forms` unless next.dj overrides them.
"""

from django import forms as _django_forms
from django.forms import (
    BoundField,
    formset_factory,
    inlineformset_factory,
    modelform_factory,
    modelformset_factory,
)

from . import checks, signals
from .autodiscover import autodiscover_forms, declare_every_action
from .backends import (
    ActionRegistration,
    FormActionBackend,
    RegistryBackendSnapshot,
    RegistryFormActionBackend,
    ResponseShaper,
)
from .base import (
    ActionAnswer,
    BaseForm,
    BaseModelForm,
    BooleanField,
    CharField,
    CheckboxInput,
    CheckboxSelectMultiple,
    ChoiceField,
    ClearableFileInput,
    DateField,
    DateInput,
    DateTimeField,
    DateTimeInput,
    DecimalField,
    DurationField,
    EmailField,
    EmailInput,
    FileField,
    FileInput,
    FloatField,
    Form,
    HiddenInput,
    ImageField,
    IntegerField,
    JSONField,
    ModelChoiceField,
    ModelForm,
    ModelMultipleChoiceField,
    MultipleChoiceField,
    NumberInput,
    PasswordInput,
    PermissionOutcome,
    RadioSelect,
    RegexField,
    Select,
    SelectMultiple,
    SlugField,
    Textarea,
    TextInput,
    TimeField,
    TimeInput,
    TypedChoiceField,
    URLField,
    URLInput,
    UUIDField,
    ValidationError,
    Widget,
)
from .decorators import action
from .dispatch.responses import ActionOutcome, ActionOutcomeKind
from .drafts import (
    CacheFormWizardBackend,
    FormWizardBackend,
    SessionFormWizardBackend,
    WizardDraft,
    posted_fields,
)
from .errors import (
    FormActionNotFoundError,
    FormStoreError,
    SessionRotationError,
    UnregisteredComponentError,
)
from .formsets import cleanup_extra_initial
from .guards import ActionGuard
from .markers import DForm
from .origin import (
    OriginMatch,
    form_origin,
    redirect_back,
    resolve_url_to_match,
    resolve_url_to_page,
    return_path,
)
from .rendering import render_origin_page
from .runs import CacheFormRunBackend, FormRunBackend, RunRecord, form_number
from .serializers import (
    FieldKind,
    FieldSpec,
    FormSectionSpec,
    FormsetRowSpec,
    FormsetSpec,
    FormSpec,
    field_spec,
    form_spec,
    formset_spec,
)
from .widgets import (
    ComponentCheckboxInput,
    ComponentCheckboxSelectMultiple,
    ComponentFileInput,
    ComponentRadioSelect,
    ComponentSelect,
    ComponentSelectMultiple,
    ComponentWidget,
)
from .wizard import FormWizard


_MISSING = object()


def __getattr__(name: str) -> object:
    """Resolve public `django.forms` names that next.dj does not override."""
    if not name.startswith("_"):
        value = getattr(_django_forms, name, _MISSING)
        if value is not _MISSING:
            return value
    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)


def __dir__() -> list[str]:
    """List the curated surface plus the public `django.forms` namespace."""
    django_public = {n for n in dir(_django_forms) if not n.startswith("_")}
    return sorted(set(__all__) | django_public)


__all__ = [
    "ActionAnswer",
    "ActionGuard",
    "ActionOutcome",
    "ActionOutcomeKind",
    "ActionRegistration",
    "BaseForm",
    "BaseModelForm",
    "BooleanField",
    "BoundField",
    "CacheFormRunBackend",
    "CacheFormWizardBackend",
    "CharField",
    "CheckboxInput",
    "CheckboxSelectMultiple",
    "ChoiceField",
    "ClearableFileInput",
    "ComponentCheckboxInput",
    "ComponentCheckboxSelectMultiple",
    "ComponentFileInput",
    "ComponentRadioSelect",
    "ComponentSelect",
    "ComponentSelectMultiple",
    "ComponentWidget",
    "DForm",
    "DateField",
    "DateInput",
    "DateTimeField",
    "DateTimeInput",
    "DecimalField",
    "DurationField",
    "EmailField",
    "EmailInput",
    "FieldKind",
    "FieldSpec",
    "FileField",
    "FileInput",
    "FloatField",
    "Form",
    "FormActionBackend",
    "FormActionNotFoundError",
    "FormRunBackend",
    "FormSectionSpec",
    "FormSpec",
    "FormStoreError",
    "FormWizard",
    "FormWizardBackend",
    "FormsetRowSpec",
    "FormsetSpec",
    "HiddenInput",
    "ImageField",
    "IntegerField",
    "JSONField",
    "ModelChoiceField",
    "ModelForm",
    "ModelMultipleChoiceField",
    "MultipleChoiceField",
    "NumberInput",
    "OriginMatch",
    "PasswordInput",
    "PermissionOutcome",
    "RadioSelect",
    "RegexField",
    "RegistryBackendSnapshot",
    "RegistryFormActionBackend",
    "ResponseShaper",
    "RunRecord",
    "Select",
    "SelectMultiple",
    "SessionFormWizardBackend",
    "SessionRotationError",
    "SlugField",
    "TextInput",
    "Textarea",
    "TimeField",
    "TimeInput",
    "TypedChoiceField",
    "URLField",
    "URLInput",
    "UUIDField",
    "UnregisteredComponentError",
    "ValidationError",
    "Widget",
    "WizardDraft",
    "action",
    "autodiscover_forms",
    "checks",
    "cleanup_extra_initial",
    "declare_every_action",
    "field_spec",
    "form_number",
    "form_origin",
    "form_spec",
    "formset_factory",
    "formset_spec",
    "inlineformset_factory",
    "modelform_factory",
    "modelformset_factory",
    "posted_fields",
    "redirect_back",
    "render_origin_page",
    "resolve_url_to_match",
    "resolve_url_to_page",
    "return_path",
    "signals",
]
