from django.http import HttpRequest
from prometheus_client import REGISTRY, generate_latest

from next.deps import current_resolver
from obs.exporter import check_scrape


@current_resolver().dependency("exposition")
def exposition(request: HttpRequest) -> bytes:
    """Return every series of the default registry for a scrape the token admits."""
    check_scrape(request)
    return generate_latest(REGISTRY)
