"""System checks for the `FormWizard` subclasses a project registers."""

from pathlib import Path

from django.conf import settings
from django.core.checks import CheckMessage
from django.forms import BaseFormSet, FileField

from next.checks import NEXT, register
from next.conf import import_class_cached, next_framework_settings
from next.forms.codes import (
    E_FORMS_WIZARD_NO_STEPS,
    E_FORMS_WIZARD_STEP_IS_FORMSET,
    E_FORMS_WIZARD_URL_PARAM_MISSING,
    W_FORMS_WIZARD_FIELD_COLLISION,
    W_FORMS_WIZARD_SESSIONS_MISSING,
    W_FORMS_WIZARD_STEP_IS_ACTION,
    W_FORMS_WIZARD_STORED_STEP_FILE_FIELD,
)
from next.forms.drafts import CacheFormWizardBackend, SessionFormWizardBackend

from .sources import diagnostics, iter_registered_actions


_PAGE_MODULE_NAME = "page.py"


@register(NEXT)
def check_form_wizard_steps(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Error when a FormWizard declares no steps."""
    return [
        E_FORMS_WIZARD_NO_STEPS.emit(
            f"FormWizard {cls_name!r} has no Meta.steps or Meta.steps is empty. "
            "Declare steps as a list of (name, FormClass) tuples."
        )
        for cls_name in diagnostics().wizard_without_steps
    ]


@register(NEXT)
def check_form_wizard_sessions(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn when wizard storage needs sessions without django.contrib.sessions."""
    if "django.contrib.sessions" in settings.INSTALLED_APPS:
        return []
    if not any(meta.wizard_class for meta in iter_registered_actions()):
        return []
    config = next_framework_settings.FORM_WIZARD_BACKEND
    backend_path = config.get("BACKEND") if isinstance(config, dict) else None
    if not isinstance(backend_path, str):
        return []
    try:
        cls = import_class_cached(backend_path)
    except ImportError:
        return []
    session_bound = isinstance(cls, type) and issubclass(
        cls, (CacheFormWizardBackend, SessionFormWizardBackend)
    )
    if not session_bound:
        return []
    return [
        W_FORMS_WIZARD_SESSIONS_MISSING.emit(
            "FormWizard subclasses are registered and the configured wizard "
            "backend needs Django sessions to store steps, but "
            "django.contrib.sessions is not in INSTALLED_APPS. Saving a step "
            "will raise ImproperlyConfigured at request time.",
            obj=settings,
        )
    ]


@register(NEXT)
def check_wizard_step_actions(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn when a wizard step class is also a registered standalone action.

    Only static Meta.steps are inspected, `get_steps` dynamics are not visible.
    """
    metas = list(iter_registered_actions())
    action_names: dict[type, str] = {}
    for meta in metas:
        form_class = meta.form_class
        name = meta.name
        if isinstance(form_class, type) and name is not None:
            action_names.setdefault(form_class, name)
    messages: list[CheckMessage] = []
    for meta in metas:
        wizard_class = meta.wizard_class
        if wizard_class is None:
            continue
        for step_name, step_class in wizard_class.static_steps():
            action_name = action_names.get(step_class)
            if action_name is None:
                continue
            messages.append(
                W_FORMS_WIZARD_STEP_IS_ACTION.emit(
                    f"Form {step_class.__name__!r} is registered as action "
                    f"{action_name!r} and is also step {step_name!r} of wizard "
                    f"{wizard_class.__name__!r}. Subclass django.forms "
                    "directly or set Meta.abstract = True on the step form."
                )
            )
    return messages


@register(NEXT)
def check_wizard_url_param_route(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Error when a page-scoped wizard's page path lacks the url_param segment.

    Only page-module wizards are inspected, as the file path maps onto the route.
    """
    messages: list[CheckMessage] = []
    for meta in iter_registered_actions():
        wizard_class = meta.wizard_class
        if wizard_class is None or meta.scope != "page":
            continue
        file_path = meta.file_path
        if not file_path:
            continue
        path = Path(file_path)
        if path.name != _PAGE_MODULE_NAME:
            continue
        url_param = getattr(getattr(wizard_class, "Meta", None), "url_param", "step")
        if f"[{url_param}]" in path.parts:
            continue
        messages.append(
            E_FORMS_WIZARD_URL_PARAM_MISSING.emit(
                f"FormWizard {wizard_class.__name__!r} is declared in "
                f"{file_path} but no [{url_param}] directory appears on that "
                "page path, so the wizard can never advance past its first "
                f"step. Add a [{url_param}] route segment or set "
                "Meta.url_param to the captured kwarg name."
            )
        )
    return messages


@register(NEXT)
def check_wizard_step_file_fields(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn when a static wizard step another step follows declares a file field.

    Only static Meta.steps are inspected, `get_steps` dynamics are not visible.
    """
    messages: list[CheckMessage] = []
    for meta in iter_registered_actions():
        wizard_class = meta.wizard_class
        if wizard_class is None:
            continue
        for step_name, step_class in wizard_class.static_steps()[:-1]:
            base_fields = getattr(step_class, "base_fields", {})
            if not any(isinstance(field, FileField) for field in base_fields.values()):
                continue
            messages.append(
                W_FORMS_WIZARD_STORED_STEP_FILE_FIELD.emit(
                    f"FormWizard {wizard_class.__name__!r} step {step_name!r} "
                    "declares a FileField and another step follows it. The draft "
                    "stores the posted data of such a step without its uploads, "
                    "so the file never reaches done(). Move the field to the "
                    "last step, whose form done() receives as form."
                )
            )
    return messages


def _is_formset(step_class: object) -> bool:
    """Return whether a step declares a formset class where a form class belongs."""
    return isinstance(step_class, type) and issubclass(step_class, BaseFormSet)


@register(NEXT)
def check_wizard_step_formsets(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Error when a static wizard step is a formset, whose rows no draft can merge.

    Only static Meta.steps are inspected, `get_steps` dynamics are not visible.
    """
    return [
        E_FORMS_WIZARD_STEP_IS_FORMSET.emit(
            f"FormWizard {wizard_class.__name__!r} step {step_name!r} is the formset "
            f"{step_class.__name__!r}. A wizard merges the cleaned data of its steps "
            "as dicts, and a formset cleans a list. Serve the formset as an action "
            "of its own, or build it inside the form of the step."
        )
        for meta in iter_registered_actions()
        if (wizard_class := meta.wizard_class) is not None
        for step_name, step_class in wizard_class.static_steps()
        if _is_formset(step_class)
    ]


def _shared_fields(wizard_class: type) -> frozenset[str]:
    """Return the field names `Meta.shared_fields` says the steps share on purpose.

    One name or a collection of names counts, and anything else acknowledges nothing.
    """
    declared = getattr(getattr(wizard_class, "Meta", None), "shared_fields", ())
    if isinstance(declared, str):
        return frozenset({declared})
    if isinstance(declared, list | tuple | set | frozenset):
        return frozenset(declared)
    return frozenset()


@register(NEXT)
def check_wizard_step_field_collisions(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn when two static wizard steps declare the same field name.

    Only static Meta.steps are inspected, and `Meta.shared_fields` clears its names.
    """
    messages: list[CheckMessage] = []
    for meta in iter_registered_actions():
        wizard_class = meta.wizard_class
        if wizard_class is None:
            continue
        owners: dict[str, list[str]] = {}
        for step_name, step_class in wizard_class.static_steps():
            for field_name in getattr(step_class, "base_fields", {}):
                owners.setdefault(field_name, []).append(step_name)
        shared = _shared_fields(wizard_class)
        for field_name, step_names in owners.items():
            if len(step_names) == 1 or field_name in shared:
                continue
            rendered = ", ".join(repr(step_name) for step_name in step_names)
            messages.append(
                W_FORMS_WIZARD_FIELD_COLLISION.emit(
                    f"Wizard {wizard_class.__name__!r}: field {field_name!r} "
                    f"is declared by steps {rendered}. get_all_cleaned_data() "
                    "keeps the last value, use get_cleaned_data_for_step() "
                    "for per-step access.",
                    hint=(
                        "Name the field in Meta.shared_fields of the wizard if its "
                        "steps share it on purpose."
                    ),
                )
            )
    return messages


__all__ = [
    "check_form_wizard_sessions",
    "check_form_wizard_steps",
    "check_wizard_step_actions",
    "check_wizard_step_field_collisions",
    "check_wizard_step_file_fields",
    "check_wizard_step_formsets",
    "check_wizard_url_param_route",
]
