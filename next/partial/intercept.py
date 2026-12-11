"""Selection of the intercept page that serves a zone request over its target."""

from typing import TYPE_CHECKING, Any

from django.core.exceptions import PermissionDenied

from next.deps import render_dep_cache
from next.intercept import intercepts
from next.pages import page
from next.pages.access import PageRefusal

from .errors import ForeignPageNotAuthorizedError
from .registry import zones_served


if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from django.http import HttpRequest

    from next.intercept import Intercept


def pick_intercept(target_file: "Path", zones: tuple[str, ...]) -> "Intercept | None":
    """Return the rule whose page serves `zones` over `target_file`, never rendering.

    The first rule serving them all wins, and one that fails to compose is skipped.
    """
    rules = intercepts.of(target_file)
    if not rules or not zones:
        return None
    return next(
        (rule for rule in rules if _serves_all(rule.file, target_file, zones)), None
    )


def refuse_intercept(
    page_path: "Path", request: "HttpRequest", url_kwargs: "Mapping[str, Any]"
) -> None:
    """Raise `ForeignPageNotAuthorizedError` when the rule of a page refuses `request`.

    Its guard steps answer with the rule, and a broken chain raises its import failure.
    """
    outcome = page.admits(page_path, request, url_kwargs, render_dep_cache(request))
    if isinstance(outcome, PageRefusal):
        error = outcome.error
        if error is not None and not isinstance(error, PermissionDenied):
            raise error
        raise ForeignPageNotAuthorizedError(page_path, outcome.status)


def resolve_served_page(
    target_file: "Path",
    zones: tuple[str, ...],
    request: "HttpRequest",
    url_kwargs: "Mapping[str, Any]",
) -> "Path":
    """Return the page that serves `zones` of `target_file`, its access checked first.

    A refused intercept raises `ForeignPageNotAuthorizedError`, never falling back.
    """
    rule = pick_intercept(target_file, zones)
    if rule is None:
        return target_file
    refuse_intercept(rule.file, request, url_kwargs)
    return rule.file


def _serves_all(page_path: "Path", target_file: "Path", zones: tuple[str, ...]) -> bool:
    """Return True when the intercept page serves every one of `zones` over a target."""
    served = zones_served(page_path, target_file)
    return all(name in served for name in zones)


__all__ = ["pick_intercept", "refuse_intercept", "resolve_served_page"]
