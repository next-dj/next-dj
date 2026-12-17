"""System checks for `NEXT_FRAMEWORK["SEO"]` and its sitemap backends."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Final

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from next.backends import resolve_backend_class
from next.checks import NEXT, SEO, register
from next.checks.common import raw_scope
from next.conf.checks import (
    error_for_unusable_path,
    error_for_wrong_shape,
    errors_for_unknown_keys,
)
from next.conf.shapes import shown
from next.seo.backends import SitemapBackend
from next.seo.codes import E_SITEMAP_BACKEND_INVALID
from next.seo.discovery import BrokenSource
from next.seo.manager import (
    BACKEND_ENTRIES,
    ROBOTS,
    ROBOTS_VALUE,
    SEO_KEYS,
    SEO_SCOPE,
    SITEMAP_BACKENDS,
    seo_manager,
    valid_backend_entries,
    valid_robots,
)


if TYPE_CHECKING:
    from django.core.checks import CheckMessage


_PREFIX: Final = f"NEXT_FRAMEWORK[{SEO_SCOPE!r}]"


def _seo_error(message: str) -> CheckMessage:
    return E_SITEMAP_BACKEND_INVALID.emit(message, obj=settings)


def _entry_errors(index: int, entry: Mapping[str, object]) -> list[CheckMessage]:
    """Return `next.seo.E013` when a `SITEMAP_BACKENDS` entry names no backend."""
    where = f"{_PREFIX}[{SITEMAP_BACKENDS!r}][{index}]"
    try:
        resolve_backend_class(entry, base=SitemapBackend)
    except (ImproperlyConfigured, ImportError) as exc:
        return [
            _seo_error(
                f"{where} names no usable sitemap backend ({exc}). Name a "
                "concrete next.seo.SitemapBackend subclass by its dotted path."
            )
        ]
    options = entry.get("OPTIONS", {})
    if not isinstance(options, Mapping):
        return [_seo_error(f"{where}['OPTIONS'] is {options!r}, expected a mapping.")]
    return []


def _robots_errors(value: object) -> list[CheckMessage]:
    """Return `next.conf.E005` for a misshapen `ROBOTS`, `next.conf.E004` for no module.

    A module or a parent package that raises on import is left to `next.seo.E015`.
    """
    where = f"{_PREFIX}[{ROBOTS!r}]"
    if not valid_robots(value):
        return [error_for_wrong_shape(where, ROBOTS_VALUE, shown(value))]
    if value is None:
        return []
    source = seo_manager.robots_source()
    if not isinstance(source, BrokenSource) or source.cause is not None:
        return []
    return [
        error_for_unusable_path(
            where,
            value,
            "names no module file the import system finds",
            "/robots.txt answers 503",
            "Name an importable module by its dotted path, such as 'config.robots'.",
        )
    ]


@register(NEXT, SEO)
def check_seo_settings(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Validate the keys, the sitemap backends and the robots module path of `SEO`.

    It reports `next.conf.E001`, `next.conf.E004`, `next.conf.E005`, `next.seo.E013`.
    """
    scope = raw_scope(SEO_SCOPE)
    if scope is None:
        return []
    errors = errors_for_unknown_keys(dict(scope), allowed=SEO_KEYS, prefix=_PREFIX)
    errors.extend(_robots_errors(scope.get(ROBOTS)))
    if SITEMAP_BACKENDS not in scope:
        return errors
    entries = scope[SITEMAP_BACKENDS]
    if not valid_backend_entries(entries):
        errors.append(
            _seo_error(
                f"{_PREFIX}[{SITEMAP_BACKENDS!r}] must be {BACKEND_ENTRIES}, got "
                f"{shown(entries)}."
            )
        )
        return errors
    for index, entry in enumerate(entries):
        errors.extend(_entry_errors(index, entry))
    return errors


__all__ = ["check_seo_settings"]
