"""System checks for the `NEXT_FRAMEWORK` keys the forms subsystem reads."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

from django.conf import settings
from django.core.checks import CheckMessage
from django.core.exceptions import ImproperlyConfigured

from next.backends import SingleBackendManager, resolve_backend_class
from next.checks import NEXT, CheckCode, register
from next.conf import import_class_cached
from next.conf.checks import error_for_misfit, error_for_wrong_shape
from next.conf.settings import user_settings
from next.conf.shapes import EMPTY, Section, misfits, options_given, shown
from next.errors import BackendNotSubclassError, BackendPathError
from next.forms.backends import FormActionBackend, ResponseShaper
from next.forms.codes import (
    E_FORMS_ANCHOR_FILES_NOT_A_SEQUENCE,
    E_FORMS_ANCHOR_FILES_NOT_STRINGS,
    E_FORMS_BACKEND_ENTRY_NOT_DICT,
    E_FORMS_BACKEND_NOT_BUILT,
    E_FORMS_BACKEND_NOT_IMPORTABLE,
    E_FORMS_BACKEND_NOT_STRING,
    E_FORMS_BACKEND_WRONG_BASE,
    E_FORMS_BACKENDS_NOT_A_SEQUENCE,
    E_FORMS_RENDER_INVALID_PAGE_NO_UID,
    E_FORMS_RUN_BACKEND_NOT_DICT,
    E_FORMS_RUN_BACKEND_NOT_IMPORTABLE,
    E_FORMS_RUN_BACKEND_NOT_STRING,
    E_FORMS_RUN_BACKEND_WRONG_BASE,
    E_FORMS_SHAPER_INVALID,
    E_FORMS_WIZARD_BACKEND_NOT_DICT,
    E_FORMS_WIZARD_BACKEND_NOT_IMPORTABLE,
    E_FORMS_WIZARD_BACKEND_NOT_STRING,
    E_FORMS_WIZARD_BACKEND_WRONG_BASE,
)
from next.forms.drafts import (
    CACHE_OPTIONS,
    SESSION_OPTIONS,
    WIZARD_OPTIONS,
    CacheFormWizardBackend,
    FormWizardBackend,
    SessionFormWizardBackend,
)
from next.forms.manager import form_action_manager
from next.forms.runs import (
    RUN_BACKEND_KEY,
    RUN_OPTIONS,
    RUN_SECTION,
    CacheFormRunBackend,
    FormRunBackend,
    run_backend_manager,
)
from next.forms.wizard import WIZARD_BACKEND_KEY, wizard_backend_manager
from next.introspect import signature_of


_FORM_ACTION_BACKEND_SETTINGS_KEY = "FORM_ACTION_BACKENDS"
_FORM_ANCHOR_FILES_SETTINGS_KEY = "FORM_ANCHOR_FILES"


@register(NEXT)
def check_form_action_backends_configuration(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Validate `FORM_ACTION_BACKENDS` shape and import paths."""
    raw = user_settings()
    if raw is None:
        return []
    configs = raw.get(_FORM_ACTION_BACKEND_SETTINGS_KEY, ())
    if not isinstance(configs, list | tuple):
        key = _FORM_ACTION_BACKEND_SETTINGS_KEY
        return [
            E_FORMS_BACKENDS_NOT_A_SEQUENCE.emit(
                f"NEXT_FRAMEWORK[{key!r}] must be a list or a tuple.", obj=settings
            )
        ]
    errors: list[CheckMessage] = []
    for index, config in enumerate(configs):
        prefix = f"NEXT_FRAMEWORK['{_FORM_ACTION_BACKEND_SETTINGS_KEY}'][{index}]"
        errors.extend(_validate_single_form_action_backend(config, prefix))
    return errors


def _validate_single_form_action_backend(
    config: object, prefix: str
) -> list[CheckMessage]:
    """Validate one `FORM_ACTION_BACKENDS` entry down to its backend class."""
    if not isinstance(config, dict):
        return [
            E_FORMS_BACKEND_ENTRY_NOT_DICT.emit(
                f"{prefix} must be a dict.", obj=settings
            )
        ]
    backend_path = config.get("BACKEND")
    if not isinstance(backend_path, str):
        return [
            E_FORMS_BACKEND_NOT_STRING.emit(
                f"{prefix}.BACKEND must be a string.", obj=settings
            )
        ]
    try:
        cls = import_class_cached(backend_path)
    except ImportError as exc:
        return [
            E_FORMS_BACKEND_NOT_IMPORTABLE.emit(
                f"{prefix}.BACKEND {backend_path!r} cannot be imported: {exc}.",
                obj=settings,
            )
        ]
    if not isinstance(cls, type) or not issubclass(cls, FormActionBackend):
        return [
            E_FORMS_BACKEND_WRONG_BASE.emit(
                f"{prefix}.BACKEND {backend_path!r} must subclass FormActionBackend.",
                obj=settings,
            )
        ]
    return []


@register(NEXT)
def check_form_action_shapers(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Resolve the response shaper of every loaded form backend (`next.forms.E024`).

    A bad `OPTIONS["SHAPER"]` would otherwise fail every form POST with a 500.
    """
    errors: list[CheckMessage] = []
    for backend in form_action_manager.backends:
        try:
            shaper: object = backend.shaper
        except ImproperlyConfigured as exc:
            errors.append(E_FORMS_SHAPER_INVALID.emit(str(exc), obj=settings))
            continue
        if not isinstance(shaper, ResponseShaper):
            errors.append(
                E_FORMS_SHAPER_INVALID.emit(
                    f"Form action backend {type(backend).__name__!r} answers through "
                    f"{shaper!r}, which lacks shape(), partial(), validating() or "
                    "validate().",
                    obj=settings,
                )
            )
    return errors


@register(NEXT)
def check_render_invalid_page_signature(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Report a `render_invalid_page` that takes no `uid` (`next.forms.E025`)."""
    return [
        E_FORMS_RENDER_INVALID_PAGE_NO_UID.emit(
            f"Form action backend {type(backend).__name__!r} overrides "
            "render_invalid_page without the keyword-only uid parameter, so every "
            "invalid submission it re-renders fails with a TypeError.",
            obj=settings,
        )
        for backend in form_action_manager.backends
        if not _takes_uid(backend.render_invalid_page)
    ]


def _takes_uid(method: Callable[..., object]) -> bool:
    """Return whether `method` accepts `uid` as a keyword, by name or through kwargs."""
    return any(
        parameter.kind is parameter.VAR_KEYWORD
        or (parameter.name == "uid" and parameter.kind is not parameter.POSITIONAL_ONLY)
        for parameter in signature_of(method).parameters.values()
    )


@dataclass(frozen=True, slots=True)
class _Entry:
    """One key naming a single backend, its codes and the options of the bundled ones.

    A `BACKEND` of no string, of no import and of another base has a code of its own.
    """

    key: str
    manager: SingleBackendManager[Any]
    base: type
    not_dict: CheckCode
    not_string: CheckCode
    not_importable: CheckCode
    wrong_base: CheckCode
    where: str
    bundled: tuple[tuple[type, Section], ...]


_WIZARD: Final = _Entry(
    key=WIZARD_BACKEND_KEY,
    manager=wizard_backend_manager,
    base=FormWizardBackend,
    not_dict=E_FORMS_WIZARD_BACKEND_NOT_DICT,
    not_string=E_FORMS_WIZARD_BACKEND_NOT_STRING,
    not_importable=E_FORMS_WIZARD_BACKEND_NOT_IMPORTABLE,
    wrong_base=E_FORMS_WIZARD_BACKEND_WRONG_BASE,
    where=WIZARD_OPTIONS,
    bundled=(
        (CacheFormWizardBackend, CACHE_OPTIONS),
        (SessionFormWizardBackend, SESSION_OPTIONS),
    ),
)

_RUN: Final = _Entry(
    key=RUN_BACKEND_KEY,
    manager=run_backend_manager,
    base=FormRunBackend,
    not_dict=E_FORMS_RUN_BACKEND_NOT_DICT,
    not_string=E_FORMS_RUN_BACKEND_NOT_STRING,
    not_importable=E_FORMS_RUN_BACKEND_NOT_IMPORTABLE,
    wrong_base=E_FORMS_RUN_BACKEND_WRONG_BASE,
    where=RUN_OPTIONS,
    bundled=((CacheFormRunBackend, RUN_SECTION),),
)


@register(NEXT)
def check_form_wizard_backend(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Validate `FORM_WIZARD_BACKEND` shape and import path."""
    return _entry_errors(_WIZARD)


@register(NEXT)
def check_form_run_backend(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Validate `FORM_RUN_BACKEND` shape and import path."""
    return _entry_errors(_RUN)


def _entry_errors(entry: _Entry) -> list[CheckMessage]:
    """Validate one entry the project wrote, down to the backend it builds."""
    raw = user_settings()
    if raw is None or entry.key not in raw:
        return []
    config = raw[entry.key]
    where = f"NEXT_FRAMEWORK[{entry.key!r}]"
    if not isinstance(config, dict):
        message = f"{where} must be a dict with a BACKEND key."
        return [entry.not_dict.emit(message, obj=settings)]
    named = f"{where}.BACKEND {config.get('BACKEND')!r}"
    try:
        cls: type = resolve_backend_class(config, base=entry.base)
        found = _option_errors(config.get("OPTIONS"), cls, entry)
        if not found:
            entry.manager.build()
    except BackendPathError:
        message = f"{where}.BACKEND must be a string that names a class."
        found = [entry.not_string.emit(message, obj=settings)]
    except ImportError as exc:
        message = f"{named} cannot be imported: {exc}."
        found = [entry.not_importable.emit(message, obj=settings)]
    except BackendNotSubclassError:
        message = f"{named} must subclass {entry.base.__name__}."
        found = [entry.wrong_base.emit(message, obj=settings)]
    except ImproperlyConfigured as exc:
        message = f"{where} builds no backend, so its first request answers 500. {exc}"
        found = [E_FORMS_BACKEND_NOT_BUILT.emit(message, obj=settings)]
    return found


def _option_errors(options: object, cls: type, entry: _Entry) -> list[CheckMessage]:
    """Return the `OPTIONS` misfits a bundled backend refuses or never reads.

    A subclass may read a key its base does not know, so only the base reports one.
    """
    found = next((pair for pair in entry.bundled if issubclass(cls, pair[0])), None)
    if found is None:
        return []
    base, section = found
    if not options_given(options):
        return [error_for_wrong_shape(entry.where, "a dict", shown(options))]
    return [
        error_for_misfit(entry.where, misfit)
        for misfit in misfits(options or EMPTY, section)
        if cls is base or not misfit.unknown
    ]


@register(NEXT)
def check_form_anchor_files(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Validate that FORM_ANCHOR_FILES is None or a collection of strings."""
    raw = user_settings()
    if raw is None:
        return []
    value = raw.get(_FORM_ANCHOR_FILES_SETTINGS_KEY)
    if value is None:
        return []
    key = _FORM_ANCHOR_FILES_SETTINGS_KEY
    if not isinstance(value, list | tuple):
        return [
            E_FORMS_ANCHOR_FILES_NOT_A_SEQUENCE.emit(
                f"NEXT_FRAMEWORK[{key!r}] must be None, a list or a tuple of strings.",
                obj=settings,
            )
        ]
    if not all(isinstance(item, str) for item in value):
        return [
            E_FORMS_ANCHOR_FILES_NOT_STRINGS.emit(
                f"NEXT_FRAMEWORK[{key!r}] must contain only strings.", obj=settings
            )
        ]
    return []


__all__ = [
    "check_form_action_backends_configuration",
    "check_form_action_shapers",
    "check_form_anchor_files",
    "check_form_run_backend",
    "check_form_wizard_backend",
]
