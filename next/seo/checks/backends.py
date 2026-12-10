"""System checks for `NEXT_FRAMEWORK["SEO"]` and its sitemap backends."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Final

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from next.backends import resolve_backend_class
from next.checks import NEXT, SEO, register
from next.checks.common import raw_scope
from next.conf.checks import errors_for_unknown_keys
from next.conf.shapes import shown
from next.seo.backends import SitemapBackend
from next.seo.codes import E_SITEMAP_BACKEND_INVALID
from next.seo.manager import (
    BACKEND_ENTRIES,
    SEO_KEYS,
    SEO_SCOPE,
    SITEMAP_BACKENDS,
    valid_backend_entries,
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


@register(NEXT, SEO)
def check_seo_settings(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Validate `SEO` keys (`next.conf.E001`) and sitemap backends (`next.seo.E013`)."""
    scope = raw_scope(SEO_SCOPE)
    if scope is None:
        return []
    errors = errors_for_unknown_keys(dict(scope), allowed=SEO_KEYS, prefix=_PREFIX)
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
