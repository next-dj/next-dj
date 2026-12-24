from django.http import HttpResponse
from prometheus_client import CONTENT_TYPE_LATEST

from next import Depends, page


page.protocol(enabled=False)


def render(exposition: bytes = Depends("exposition")) -> HttpResponse:
    """Answer an admitted scrape with the exposition the dependency checked."""
    return HttpResponse(exposition, content_type=CONTENT_TYPE_LATEST)
