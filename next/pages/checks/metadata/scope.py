"""System checks for the `METADATA` scope and its `DEFAULTS` tier."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any, Final, NamedTuple, cast

from django.conf import settings
from django.core.checks import CheckMessage, Tags
from django.core.exceptions import ImproperlyConfigured

from next.checks import NEXT, SEO, register
from next.checks.common import RunMemo, raw_scope
from next.conf.checks import errors_for_unknown_keys
from next.conf.shapes import texts
from next.pages.codes import (
    E_METADATA_CANONICAL_QUERY_INVALID,
    E_METADATA_DEFAULTS_INVALID,
    E_METADATA_RENDERER_INVALID,
    E_METADATA_TITLE_EMPTY,
    E_METADATA_TITLE_TEMPLATE_WITHOUT_DEFAULT,
    W_METADATA_JSONLD_ID_DUPLICATE,
    W_METADATA_SETTINGS_REPLACE,
)
from next.pages.errors import PageMetadataShapeError
from next.pages.metadata.backends import configured_renderer_class
from next.pages.metadata.ld import raw_id
from next.pages.metadata.normalize import normalize_site_metadata
from next.pages.metadata.scope import (
    CANONICAL_QUERY_SHAPE,
    DEFAULTS_SHAPE,
    METADATA_KEYS,
    SITE_SOURCE,
    defaults_valid,
)


if TYPE_CHECKING:
    from next.pages.metadata.markers import Segment

    from .pages import MetadataPage


_SCOPE_PREFIX: Final = "NEXT_FRAMEWORK['METADATA']"


def raw_metadata_scope() -> dict[str, Any] | None:
    """Return the raw `METADATA` scope, or `None` where `next.conf.E005` reports it."""
    return cast("dict[str, Any] | None", raw_scope("METADATA"))


type _SiteDefaults = tuple["Segment | None", CheckMessage | None]

_site_defaults: RunMemo[_SiteDefaults] = RunMemo()


def site_defaults(scope: dict[str, Any]) -> _SiteDefaults:
    """Normalise the raw `DEFAULTS` once per check run, or return `next.pages.E055`."""
    return _site_defaults.get(scope, lambda: _normalised_defaults(scope))


def _normalised_defaults(scope: dict[str, Any]) -> _SiteDefaults:
    defaults = scope.get("DEFAULTS", {})
    if not defaults_valid(defaults):
        return None, E_METADATA_DEFAULTS_INVALID.emit(
            f"{SITE_SOURCE} must be {DEFAULTS_SHAPE}, got "
            f"{type(defaults).__name__!r}, so the first render raises.",
            obj=settings,
        )
    try:
        return normalize_site_metadata(defaults, source=SITE_SOURCE), None
    except PageMetadataShapeError as exc:
        return None, E_METADATA_DEFAULTS_INVALID.emit(
            f"{exc}. The keys of DEFAULTS are the lower-case metadata keys a "
            "page.py declares, and the title takes only the template and "
            "default form.",
            obj=settings,
        )


class DeclaredSegment(NamedTuple):
    """One segment a source declares, with the object a check reports it on."""

    source: str
    obj: object
    segment: Segment


def declared_segments(pages: list[MetadataPage]) -> list[DeclaredSegment]:
    """Return the settings segment and the own dict of every page that normalised."""
    scope = raw_metadata_scope()
    site = None if scope is None else site_defaults(scope)[0]
    found = [] if site is None else [DeclaredSegment(SITE_SOURCE, settings, site)]
    found.extend(
        DeclaredSegment(str(entry.page_path), str(entry.page_path), entry.segment)
        for entry in pages
        if entry.segment is not None
    )
    return found


def duplicate_ids(segment: Segment) -> list[str]:
    """Return the JSON-LD `@id` values one segment declares more than once."""
    counts = Counter(
        ident for item in segment.metadata.jsonld if (ident := raw_id(item)) is not None
    )
    return sorted(ident for ident, count in counts.items() if count > 1)


def segment_errors(segment: Segment, *, source: str, obj: object) -> list[CheckMessage]:
    """Return `next.pages.E021`, `next.pages.E026`, `next.pages.W010` for a segment."""
    errors: list[CheckMessage] = []
    spec = segment.title
    if spec is not None and spec.template is not None and spec.default is None:
        errors.append(
            E_METADATA_TITLE_TEMPLATE_WITHOUT_DEFAULT.emit(
                f"{source} declares a title template without a default, so a page "
                "without a title of its own renders none. Add title.default.",
                obj=obj,
            )
        )
    if spec is not None and any(
        isinstance(value, str) and not value
        for value in (spec.text, spec.default, spec.absolute)
    ):
        errors.append(
            E_METADATA_TITLE_EMPTY.emit(
                f"{source} declares an empty title, which renders an empty <title>. "
                "Give the title text, or drop the key so the chain default applies.",
                obj=obj,
            )
        )
    duplicates = duplicate_ids(segment)
    if duplicates:
        errors.append(
            W_METADATA_JSONLD_ID_DUPLICATE.emit(
                f"{source} declares several JSON-LD objects with the @id "
                f"{', '.join(map(repr, duplicates))}, and only the last one "
                "renders. Merge them into one object.",
                obj=obj,
            )
        )
    return errors


def renderer_errors() -> list[CheckMessage]:
    """Return `next.pages.E056` when `METADATA["RENDERER"]` names no concrete renderer.

    Resolving the path imports its module, and the class is never instantiated.
    """
    try:
        configured_renderer_class()
    except ImproperlyConfigured as exc:
        return [
            E_METADATA_RENDERER_INVALID.emit(
                f"{exc} Every page render raises until it is fixed. Name a concrete "
                "subclass of next.pages.MetadataRenderer, or drop the key for the "
                "default.",
                obj=settings,
            )
        ]
    return []


@register(Tags.templates, NEXT, SEO)
def check_metadata_settings_scope(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Validate the `METADATA` options, and the `DEFAULTS` tier like a page.

    A `Replace` in `DEFAULTS` has nothing to replace and earns `next.pages.W011`.
    """
    scope = raw_metadata_scope()
    if scope is None:
        return []
    errors = errors_for_unknown_keys(scope, allowed=METADATA_KEYS, prefix=_SCOPE_PREFIX)
    errors.extend(renderer_errors())
    query = scope.get("CANONICAL_QUERY", [])
    if not texts(query):
        errors.append(
            E_METADATA_CANONICAL_QUERY_INVALID.emit(
                f"{_SCOPE_PREFIX}['CANONICAL_QUERY'] must be {CANONICAL_QUERY_SHAPE}, "
                f"got {query!r}, so the first canonical URL raises.",
                obj=settings,
            )
        )
    segment, error = site_defaults(scope)
    if error is not None:
        errors.append(error)
    if segment is not None:
        errors.extend(segment_errors(segment, source=SITE_SOURCE, obj=settings))
        if segment.replaced:
            keys = ", ".join(sorted(segment.replaced))
            errors.append(
                W_METADATA_SETTINGS_REPLACE.emit(
                    f"{SITE_SOURCE} wraps {keys} in Replace or RESET, which has no "
                    "inherited value to replace there. Write the value itself.",
                    obj=settings,
                )
            )
    return errors


__all__ = [
    "DeclaredSegment",
    "check_metadata_settings_scope",
    "declared_segments",
    "duplicate_ids",
    "raw_metadata_scope",
    "segment_errors",
    "site_defaults",
]
