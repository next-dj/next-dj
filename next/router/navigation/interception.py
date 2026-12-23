"""The layer a link to an intercepted page opens under `INTERCEPT = "links"`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.http import Http404

from next.conf.router import InterceptMode, router_settings
from next.forms.origin import resolve_url_to_match
from next.intercept import Intercept, intercepts
from next.pages import page
from next.pages.access import PageRefusal
from next.partial.headers import partial_intent
from next.partial.patches import Patches
from next.partial.registry import zones_served
from next.utils import is_within

from .clearing import stamp
from .envelopes import answered
from .intent import origin_path, target_href
from .shedding import refused_prefetch


if TYPE_CHECKING:
    from pathlib import Path

    from django.http import HttpRequest
    from django.http.response import HttpResponseBase

    from next.forms.origin import OriginMatch


def _depth(rule: Intercept) -> int:
    """Return how deep the host of `rule` sits, so the nearest host to a page leads."""
    return len(rule.host.parts)


def _layer_zone(
    rules: tuple[Intercept, ...], file_path: Path, source: Path
) -> str | None:
    """Return the first zone of the intercept whose host holds `source` the nearest.

    A zone GET of the page with that zone selects the same intercept.
    """
    for rule in sorted(rules, key=_depth, reverse=True):
        if is_within(source, rule.host):
            served = zones_served(rule.file, file_path)
            if served:
                return served[0]
    return None


def _hidden(request: HttpRequest, source: Path, match: OriginMatch) -> bool:
    """Whether the page a client names as its origin answers this visitor a 404."""
    outcome = page.admits(source, request, match.url_kwargs, {}, visit_url=match.origin)
    return isinstance(outcome, PageRefusal) and isinstance(outcome.error, Http404)


def intercepted(request: HttpRequest, file_path: Path) -> HttpResponseBase | None:
    """Answer a link to an intercepted page with its layer under `INTERCEPT = "links"`.

    The URL itself, a page outside every host of its intercepts or no origin renders,
    and an origin that hides from the visitor counts as none.
    """
    if router_settings().intercept != InterceptMode.LINKS:
        return None
    origin = origin_path(request)
    href = target_href(request)
    rules = intercepts.of(file_path)
    if origin is None or origin == href or not rules:
        return None
    match = resolve_url_to_match(origin, request)
    if match is None or match.page_path is None:
        return None
    zone = _layer_zone(rules, file_path, match.page_path)
    if zone is None or _hidden(request, match.page_path, match):
        return None
    if partial_intent(request).prefetch:
        return refused_prefetch()
    return stamp(answered(Patches(request).layer_open(zone=zone, href=href)), request)


__all__ = ["intercepted"]
