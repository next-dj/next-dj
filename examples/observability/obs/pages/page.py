from django.http import HttpRequest
from obs import metrics
from obs.cdn import BABEL, REACT, REACT_DOM
from obs.forms import poll_for, refresh_from_query

from next import context
from next.pages import MetadataDict


metadata: MetadataDict = {"robots": {"index": False}}

scripts = [REACT, REACT_DOM, BABEL]


@context("totals")
def totals() -> dict[str, int]:
    """Return the headline counters every overview tile reads from.

    No other zone reads it, so a GET of another zone skips the five aggregations.
    """
    return {
        "pages_rendered": metrics.total_for_kind("pages.rendered"),
        "components_rendered": metrics.total_for_kind("components.rendered"),
        "actions_dispatched": metrics.total_for_kind("forms.action_dispatched"),
        "html_injections": metrics.read_kind("assets").get("html_injected", 0),
        "boundary_failures": metrics.total_for_kind("boundaries.failed"),
    }


@context("refresh_interval")
def refresh_interval(request: HttpRequest) -> str | None:
    """Return the poll interval of the totals from `?refresh=`, `None` for off.

    A tick GETs the address-bar URL, so each one reads the choice the URL holds.
    """
    return poll_for(refresh_from_query(request.GET))


@context("refresh")
def refresh(request: HttpRequest) -> str:
    """Return the auto-refresh choice of `?refresh=` the picker marks as active."""
    return refresh_from_query(request.GET)
