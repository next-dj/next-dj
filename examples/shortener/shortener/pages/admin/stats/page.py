from django.http import HttpRequest
from shortener.cache import apply_clicks, pending_clicks
from shortener.services import link_totals
from shortener.signals import action_counts

from next import context, page
from next.pages import MetadataDict


metadata: MetadataDict = {"title": "Stats"}

page.transaction(atomic="writes")


@context("totals")
def totals(request: HttpRequest) -> dict[str, int]:
    """Persist the cached clicks first when the request asks to sync, then count."""
    if request.GET.get("sync"):
        apply_clicks()
    return {**link_totals(), "pending": sum(pending_clicks().values())}


@context("form_actions")
def form_actions() -> dict[str, int]:
    return action_counts()
