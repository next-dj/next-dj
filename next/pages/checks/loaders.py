"""System check for every `NEXT_FRAMEWORK['TEMPLATE_LOADERS']` entry."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.conf import settings

from next.checks import NEXT, register
from next.conf import import_class_cached, next_framework_settings
from next.pages.codes import (
    E_PAGE_LOADER_ENTRY_NOT_STRING,
    E_PAGE_LOADER_IMPORT_FAILED,
    E_PAGE_LOADER_NOT_TEMPLATE_LOADER,
)
from next.pages.loaders import TemplateLoader


if TYPE_CHECKING:
    from django.core.checks import CheckMessage


@register(NEXT)
def check_template_loaders(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Validate every `NEXT_FRAMEWORK['TEMPLATE_LOADERS']` entry."""
    try:
        configured = next_framework_settings.TEMPLATE_LOADERS
    except (AttributeError, ImportError):  # pragma: no cover
        return []

    messages: list[CheckMessage] = []
    for index, entry in enumerate(configured):
        if not isinstance(entry, str):
            messages.append(
                E_PAGE_LOADER_ENTRY_NOT_STRING.emit(
                    f"NEXT_FRAMEWORK['TEMPLATE_LOADERS'][{index}] must be a dotted "
                    f"path string, got {type(entry).__name__!r}.",
                    obj=settings,
                )
            )
            continue
        try:
            cls = import_class_cached(entry)
        except ImportError as exc:
            messages.append(
                E_PAGE_LOADER_IMPORT_FAILED.emit(
                    f"NEXT_FRAMEWORK['TEMPLATE_LOADERS'][{index}]={entry!r} "
                    f"cannot be imported: {exc}.",
                    obj=settings,
                )
            )
            continue
        if not isinstance(cls, type) or not issubclass(cls, TemplateLoader):
            messages.append(
                E_PAGE_LOADER_NOT_TEMPLATE_LOADER.emit(
                    f"NEXT_FRAMEWORK['TEMPLATE_LOADERS'][{index}]={entry!r} is "
                    "not a TemplateLoader subclass.",
                    obj=settings,
                )
            )
    return messages


__all__ = ["check_template_loaders"]
