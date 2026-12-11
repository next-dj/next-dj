from obs import metrics
from obs.cdn import BABEL, REACT, REACT_DOM

from next import context
from next.pages import MetadataDict


metadata: MetadataDict = {"robots": {"index": False}}

scripts = [REACT, REACT_DOM, BABEL]


@context("totals", zone="overview-totals")
def totals() -> dict[str, int]:
    """Return the headline counters every overview tile reads from.

    The `zone=` binding keeps the five aggregations off a GET of any other zone.
    """
    return {
        "pages_rendered": metrics.total_for_kind("pages.rendered"),
        "components_rendered": metrics.total_for_kind("components.rendered"),
        "actions_dispatched": metrics.total_for_kind("forms.action_dispatched"),
        "html_injections": metrics.read_kind("assets").get("html_injected", 0),
        "boundary_failures": metrics.total_for_kind("boundaries.failed"),
    }
