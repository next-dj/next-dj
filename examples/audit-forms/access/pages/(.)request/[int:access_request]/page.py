from access.models import AccessRequest
from django.utils.timesince import timesince

from next import context
from next.deps import DObject


@context("age", inherit_context=True)
def age(access_request: DObject[AccessRequest]) -> str:
    """Return how long ago the request came in, which both peeks show in the header."""
    return timesince(access_request.created_at)
