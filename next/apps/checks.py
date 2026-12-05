"""System checks for next-dj template engine wiring."""

from __future__ import annotations

import pkgutil
from importlib import import_module

from django.conf import settings
from django.core.checks import CheckMessage, Tags
from django.template import Library

import next.templatetags
from next.checks import NEXT, CheckCode, declared_codes, register

from .areas import CODE_MODULES
from .codes import (
    W_APPS_BUILTIN_TAG_LIBRARY_UNLISTED,
    W_APPS_DJANGO_TEMPLATES_MISSING,
    W_APPS_SILENCED_CHECK_UNKNOWN,
)
from .templates import _BUILTIN_MODULES, _DJANGO_BACKEND


@register(Tags.templates, NEXT)
def check_django_templates_backend_present(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn when no DjangoTemplates engine carries the next-dj tags."""
    engines = getattr(settings, "TEMPLATES", [])
    if any(engine.get("BACKEND") == _DJANGO_BACKEND for engine in engines):
        return []
    return [
        W_APPS_DJANGO_TEMPLATES_MISSING.emit(
            "next-dj template tags require a DjangoTemplates backend. "
            "None is configured, so the {% %} tags will be unavailable.",
            obj=settings,
        )
    ]


def _iter_tag_library_modules() -> list[str]:
    """Return the dotted names of tag library modules under next.templatetags.

    A module counts when its `register` attribute is a Django `Library`.
    """
    found: list[str] = []
    package_path = next.templatetags.__path__
    package_name = next.templatetags.__name__
    for module_info in pkgutil.iter_modules(package_path):
        if module_info.ispkg:
            continue
        dotted = f"{package_name}.{module_info.name}"
        module = import_module(dotted)
        if isinstance(getattr(module, "register", None), Library):
            found.append(dotted)
    return found


@register(Tags.templates, NEXT)
def check_builtin_tag_libraries_complete(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn when a tag library is not registered as a builtin (`next.apps.W002`).

    A module left out of `_BUILTIN_MODULES` installs into no engine, so its tags fail.
    """
    builtins = set(_BUILTIN_MODULES)
    return [
        W_APPS_BUILTIN_TAG_LIBRARY_UNLISTED.emit(
            f"Tag library {dotted!r} exposes a Library but is not listed in "
            "next.apps.templates._BUILTIN_MODULES, so it never installs as a "
            "template builtin. Add it to the tuple to register its tags.",
            obj=dotted,
        )
        for dotted in _iter_tag_library_modules()
        if dotted not in builtins
    ]


def _silences_nothing(entry: str | CheckCode) -> CheckMessage:
    """Build the warning for a `SILENCED_SYSTEM_CHECKS` entry that silences nothing."""
    if isinstance(entry, CheckCode):
        return W_APPS_SILENCED_CHECK_UNKNOWN.emit(
            f"SILENCED_SYSTEM_CHECKS lists the CheckCode of {entry.id!r} rather than "
            "the id, and Django compares entries as strings, so it silences nothing.",
            hint=f"Write the id itself, {entry.id!r}, or `.id` of the constant.",
            obj=settings,
        )
    return W_APPS_SILENCED_CHECK_UNKNOWN.emit(
        f"SILENCED_SYSTEM_CHECKS lists {entry!r}, which is no check id of "
        "next-dj, so it silences nothing.",
        hint="Correct the entry or remove it. `manage.py check` prints the id "
        "of every message, and the system checks reference lists them all.",
        obj=settings,
    )


@register(NEXT)
def check_silenced_checks_known(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn on a `SILENCED_SYSTEM_CHECKS` entry that is a `CheckCode` or unknown id."""
    known = {
        code.id for module in CODE_MODULES for code in declared_codes(module).values()
    }
    unknown = dict.fromkeys(
        entry
        for entry in getattr(settings, "SILENCED_SYSTEM_CHECKS", [])
        if isinstance(entry, CheckCode)
        or (isinstance(entry, str) and entry.startswith("next.") and entry not in known)
    )
    return [_silences_nothing(entry) for entry in unknown]


__all__ = [
    "check_builtin_tag_libraries_complete",
    "check_django_templates_backend_present",
    "check_silenced_checks_known",
]
