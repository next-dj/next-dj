from django.http import HttpRequest

from next.deps import current_resolver
from notes.middleware import get_active_tenant
from notes.models import Tenant


@current_resolver().dependency("scope")
def scope(request: HttpRequest) -> Tenant | None:
    """Return the tenant of the request, which narrows every note lookup."""
    return get_active_tenant(request)
