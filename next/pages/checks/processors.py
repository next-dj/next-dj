"""System checks for the context processors a page render runs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django.apps import apps
from django.conf import settings
from django.core.checks import CheckMessage, Tags
from django.utils.module_loading import import_string

from next.checks import NEXT, register
from next.conf import next_framework_settings
from next.introspect import signature_of
from next.pages.codes import (
    E_PAGE_PROCESSOR_REQUEST_PARAMETER,
    E_PAGE_REQUEST_PROCESSOR_MISSING,
)


if TYPE_CHECKING:
    from collections.abc import Sequence


REQUEST_CONTEXT_PROCESSOR = "django.template.context_processors.request"


@register(Tags.templates, NEXT)
def check_request_in_context(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Ensure `request` is in the template context (required for `{% form %}`)."""
    # Through the registry, so an `AppConfig` path in `INSTALLED_APPS` counts too.
    if not apps.is_installed("next"):
        return []

    errors: list[CheckMessage] = []
    templates = getattr(settings, "TEMPLATES", [])

    for i, config in enumerate(templates):
        if not isinstance(config, dict):
            continue
        if REQUEST_CONTEXT_PROCESSOR not in _processors(config):
            msg = (
                f"TEMPLATES[{i}]: 'request' must be in template context "
                "when using next (required for {% form %} and CSRF). Add "
                "'django.template.context_processors.request' to "
                "OPTIONS.context_processors."
            )
            errors.append(E_PAGE_REQUEST_PROCESSOR_MISSING.emit(msg, obj=settings))
    return errors


@register(Tags.templates, NEXT)
def check_context_processor_signature(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Report a context processor that cannot take the request (`next.pages.E012`)."""
    errors: list[CheckMessage] = []
    for backend_index, backend in _iter_page_backend_configs():
        for processor_index, path in enumerate(_processors(backend)):
            if not isinstance(path, str):
                continue
            loc = (
                f"NEXT_FRAMEWORK['PAGE_BACKENDS'][{backend_index}]"
                f".OPTIONS.context_processors[{processor_index}]"
            )
            message = _check_processor_request_parameter(path, loc)
            if message is not None:
                errors.append(message)
    return errors


def _processors(config: dict[str, Any]) -> Sequence[object]:
    """Return the context processors a config lists, none for a malformed shape.

    A malformed shape has an error of its own, so it must not crash the whole run.
    """
    options = config.get("OPTIONS", {})
    if not isinstance(options, dict):
        return []
    processors = options.get("context_processors")
    return processors if isinstance(processors, list | tuple) else []


def _iter_page_backend_configs() -> list[tuple[int, dict[str, Any]]]:
    """Return the indexed page backend dicts, read through the settings façade.

    A project naming no backend is checked on the defaults it actually runs.
    """
    return [
        (index, backend)
        for index, backend in enumerate(next_framework_settings.PAGE_BACKENDS)
        if isinstance(backend, dict)
    ]


def _check_processor_request_parameter(
    processor_path: str, location: str
) -> CheckMessage | None:
    """Return an error when the callable at `processor_path` cannot take the request.

    Django and the page render call `processor(request)`, so the parameter name is free.
    """
    try:
        callable_obj = import_string(processor_path)
    except (ImportError, ValueError):
        return None
    if not callable(callable_obj):
        return None
    try:
        sig = signature_of(callable_obj)
    except (TypeError, ValueError):
        return None
    try:
        sig.bind(None)
    except TypeError:
        return E_PAGE_PROCESSOR_REQUEST_PARAMETER.emit(
            f"{location} points at {processor_path!r}, which cannot be called with "
            "the request as its one positional argument, as Django calls a context "
            "processor.",
            hint="Accept the request as one positional parameter, named `_request` "
            "when the processor does not read it.",
            obj=settings,
        )
    return None


__all__ = [
    "REQUEST_CONTEXT_PROCESSOR",
    "check_context_processor_signature",
    "check_request_in_context",
]
