from django.http import HttpRequest, HttpResponse
from obs.exporter import check_scrape
from prometheus_client import CONTENT_TYPE_LATEST

from next import Depends, context


@context("scrape_admitted", guard=True)
def scrape_admitted(request: HttpRequest) -> bool:
    """Refuse an action or a morph that names this page without an admitted scrape."""
    check_scrape(request)
    return True


def render(exposition: bytes = Depends("exposition")) -> HttpResponse:
    """Answer an admitted scrape with the exposition the dependency checked."""
    return HttpResponse(exposition, content_type=CONTENT_TYPE_LATEST)
