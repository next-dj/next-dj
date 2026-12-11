"""System checks for the `NEXT_FRAMEWORK` keys the forms subsystem reads."""

from collections.abc import Callable

from django.conf import settings
from django.core.checks import CheckMessage
from django.core.exceptions import ImproperlyConfigured

from next.checks import NEXT, register
from next.conf import import_class_cached
from next.conf.checks import error_for_misfit, error_for_wrong_shape
from next.conf.settings import user_settings
from next.conf.shapes import Section, misfits, shown
from next.forms.backends import FormActionBackend, ResponseShaper
from next.forms.codes import (
    E_FORMS_ANCHOR_FILES_NOT_A_SEQUENCE,
    E_FORMS_ANCHOR_FILES_NOT_STRINGS,
    E_FORMS_BACKEND_ENTRY_NOT_DICT,
    E_FORMS_BACKEND_NOT_IMPORTABLE,
    E_FORMS_BACKEND_NOT_STRING,
    E_FORMS_BACKEND_WRONG_BASE,
    E_FORMS_BACKENDS_NOT_A_SEQUENCE,
    E_FORMS_RENDER_INVALID_PAGE_NO_UID,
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
    usable_options,
)
from next.forms.manager import form_action_manager
from next.introspect import signature_of


_FORM_ACTION_BACKEND_SETTINGS_KEY = "FORM_ACTION_BACKENDS"
_FORM_WIZARD_BACKEND_SETTINGS_KEY = "FORM_WIZARD_BACKEND"
_FORM_ANCHOR_FILES_SETTINGS_KEY = "FORM_ANCHOR_FILES"


@register(NEXT)
def check_form_action_backends_configuration(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Validate `FORM_ACTION_BACKENDS` shape and import paths."""
    raw = user_settings()
    if raw is None:
        return []
    configs = raw.get(_FORM_ACTION_BACKEND_SETTINGS_KEY)
    if configs is None:
        return []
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
                    f"{shaper!r}, which defines no shape() and validate().",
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


@register(NEXT)
def check_form_wizard_backend(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Validate `FORM_WIZARD_BACKEND` shape and import path."""
    raw = user_settings()
    if raw is None:
        return []
    config = raw.get(_FORM_WIZARD_BACKEND_SETTINGS_KEY)
    if config is None:
        return []
    return _validate_form_wizard_backend(config)


def _validate_form_wizard_backend(config: object) -> list[CheckMessage]:
    """Validate the `FORM_WIZARD_BACKEND` entry down to its backend class."""
    key = _FORM_WIZARD_BACKEND_SETTINGS_KEY
    if not isinstance(config, dict):
        return [
            E_FORMS_WIZARD_BACKEND_NOT_DICT.emit(
                f"NEXT_FRAMEWORK[{key!r}] must be a dict with a BACKEND key.",
                obj=settings,
            )
        ]
    backend_path = config.get("BACKEND")
    if not isinstance(backend_path, str):
        return [
            E_FORMS_WIZARD_BACKEND_NOT_STRING.emit(
                f"NEXT_FRAMEWORK[{key!r}].BACKEND must be a string.", obj=settings
            )
        ]
    try:
        cls = import_class_cached(backend_path)
    except ImportError as exc:
        return [
            E_FORMS_WIZARD_BACKEND_NOT_IMPORTABLE.emit(
                f"NEXT_FRAMEWORK[{key!r}].BACKEND {backend_path!r} cannot be "
                f"imported: {exc}.",
                obj=settings,
            )
        ]
    if not (isinstance(cls, type) and issubclass(cls, FormWizardBackend)):
        return [
            E_FORMS_WIZARD_BACKEND_WRONG_BASE.emit(
                f"NEXT_FRAMEWORK[{key!r}].BACKEND {backend_path!r} must subclass "
                "FormWizardBackend.",
                obj=settings,
            )
        ]
    section = next((held for base, held in _BUNDLED if issubclass(cls, base)), None)
    return [] if section is None else _option_errors(config.get("OPTIONS", {}), section)


_BUNDLED: tuple[tuple[type[FormWizardBackend], Section], ...] = (
    (CacheFormWizardBackend, CACHE_OPTIONS),
    (SessionFormWizardBackend, SESSION_OPTIONS),
)


def _option_errors(options: object, section: Section) -> list[CheckMessage]:
    """Return the `OPTIONS` misfits a bundled wizard backend refuses when built."""
    if not usable_options(options):
        return [error_for_wrong_shape(WIZARD_OPTIONS, "a dict", shown(options))]
    return [
        error_for_misfit(WIZARD_OPTIONS, misfit)
        for misfit in misfits(options, section)
        if not misfit.unknown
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
    "check_form_wizard_backend",
]
