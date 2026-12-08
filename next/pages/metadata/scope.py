"""The memoised read of `NEXT_FRAMEWORK["METADATA"]`, its options and settings tier."""

import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Final, NamedTuple, TypeGuard

from django.http import HttpRequest

from next.caches import FRAMEWORK, memo
from next.conf.defaults import DEFAULTS
from next.conf.scopes import scope_setting
from next.conf.settings import fail_loudly
from next.conf.shapes import texts
from next.diagnostics import FailureLog, mark_degraded
from next.pages.errors import PageMetadataShapeError
from next.site import site_indexable
from next.site.config import site_config

from .markers import REFUSED_ROBOTS, Metadata, Segment
from .normalize import normalize_site_metadata


SITE_SOURCE: Final = "NEXT_FRAMEWORK['METADATA']['DEFAULTS']"
"""The source name the settings segment reports in its shape errors."""

SITE_NAME_SOURCE: Final = "NEXT_FRAMEWORK['SITE']['NAME']"
"""The source a `site_name` read off the site scope rather than `DEFAULTS` names."""

METADATA_KEYS: Final = frozenset(DEFAULTS["METADATA"])
"""The keys a `NEXT_FRAMEWORK["METADATA"]` mapping may carry."""

_failures: Final = FailureLog(logging.getLogger(__name__))


CANONICAL_QUERY_SHAPE: Final = "a list of query parameter names"
"""What a `CANONICAL_QUERY` value must be, as its read and its check name it."""

DEFAULTS_SHAPE: Final = "a mapping of metadata keys"
"""What a `DEFAULTS` value must be, as its read and its check name it."""


def defaults_valid(value: object) -> TypeGuard[Mapping[str, object]]:
    """Whether `value` is a usable `DEFAULTS`, a mapping its normalisation reads."""
    return isinstance(value, Mapping)


@dataclass(frozen=True, slots=True)
class MetadataOptions:
    """The upper-case options of the `METADATA` scope, refused when misfit."""

    canonical_query: tuple[str, ...] = ()


def _defaults() -> Mapping[str, object]:
    """Return `DEFAULTS`, refusing a value that is not a mapping."""
    return scope_setting("METADATA", "DEFAULTS", defaults_valid, DEFAULTS_SHAPE)


@memo(FRAMEWORK)
def metadata_options() -> MetadataOptions:
    """Return the options of the metadata scope, refusing a misfit value."""
    query = scope_setting("METADATA", "CANONICAL_QUERY", texts, CANONICAL_QUERY_SHAPE)
    return MetadataOptions(canonical_query=tuple(query))


class SiteTier(NamedTuple):
    """The settings segment and the shape error that refused `DEFAULTS`, if any."""

    segment: Segment
    refusal: PageMetadataShapeError | None = None


@memo(FRAMEWORK)
def site_tier() -> SiteTier:
    """Return the settings defaults as the outermost segment of every chain.

    A non-mapping `DEFAULTS` raises, one the schema refuses only under `fail_loudly()`.
    """
    try:
        tier = SiteTier(normalize_site_metadata(_defaults(), source=SITE_SOURCE))
    except PageMetadataShapeError as exc:
        if fail_loudly():
            raise
        refused = Segment(SITE_SOURCE, Metadata(robots=REFUSED_ROBOTS))
        tier = SiteTier(refused, exc)
    segment = tier.segment
    name = site_config().name
    if segment.metadata.site_name is None and name is not None:
        segment = replace(segment, metadata=replace(segment.metadata, site_name=name))
    return tier._replace(segment=segment)


def site_segment() -> Segment:
    """Return the segment of `site_tier`, memoised until the settings reload."""
    return site_tier().segment


def contain_site_refusal() -> None:
    """Mark the current render degraded while `DEFAULTS` is refused.

    Such a render skips shared caches, and the refusal is logged at `FailureLog` rate.
    """
    refusal = site_tier().refusal
    if refusal is None:
        return
    mark_degraded()
    _failures.warn(
        SITE_SOURCE,
        "%s, so every page renders under noindex without the defaults. Run "
        "manage.py check to see what to fix.",
        refusal,
    )


def site_name_source() -> str:
    """Return the setting the `site_name` of the settings tier comes from."""
    declared = _defaults().get("site_name") is not None
    return SITE_SOURCE if declared else SITE_NAME_SOURCE


def noindexed(meta: Metadata, *, request: HttpRequest | None = None) -> bool:
    """Whether a page stays out of the index, by the site rule or its own robots."""
    return not site_indexable(request) or meta.noindex


def forget_metadata_scope(**kwargs: object) -> None:
    """Drop the memoised settings tier and options, so a reload takes effect."""
    site_tier.cache_clear()
    metadata_options.cache_clear()


__all__ = [
    "CANONICAL_QUERY_SHAPE",
    "DEFAULTS_SHAPE",
    "METADATA_KEYS",
    "SITE_NAME_SOURCE",
    "SITE_SOURCE",
    "MetadataOptions",
    "SiteTier",
    "contain_site_refusal",
    "defaults_valid",
    "forget_metadata_scope",
    "metadata_options",
    "noindexed",
    "site_name_source",
    "site_segment",
    "site_tier",
]
