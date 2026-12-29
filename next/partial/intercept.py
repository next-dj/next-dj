"""Selection of the intercept page that serves a zone request over its target."""

from typing import TYPE_CHECKING

from next.intercept import Intercept, intercepts
from next.pages.access import PageRefusal

from .headers import partial_intent
from .registry import zones_served
from .signals import intercept_access_denied


if TYPE_CHECKING:
    from pathlib import Path

    from django.http import HttpRequest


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


def served_page(request: "HttpRequest", page_path: "Path") -> "Path":
    """Return the intercept serving the zones of `request` over `page_path`, else it.

    The pick reads no method and checks no access, so the caller admits what it gets.
    """
    rule = pick_intercept(page_path, partial_intent(request).zones)
    return page_path if rule is None else rule.file


def intercept_refused(
    request: "HttpRequest", target: "Path", refusal: PageRefusal
) -> None:
    """Send `intercept_access_denied` for the intercept over `target` that refused."""
    if intercept_access_denied.has_listeners(Intercept):
        intercept_access_denied.send_robust(
            sender=Intercept,
            file_path=refusal.file_path,
            target_file=target,
            request=request,
            status=refusal.status,
            reason="raised" if refusal.error is not None else "response",
        )


class InterceptServing:
    """The serving port the forms area reads, the intercept pick and its refusal."""

    __slots__ = ()

    pick = staticmethod(served_page)
    refused = staticmethod(intercept_refused)


def _serves_all(page_path: "Path", target_file: "Path", zones: tuple[str, ...]) -> bool:
    """Return True when the intercept page serves every one of `zones` over a target."""
    served = zones_served(page_path, target_file)
    return all(name in served for name in zones)


__all__ = ["InterceptServing", "intercept_refused", "pick_intercept", "served_page"]
