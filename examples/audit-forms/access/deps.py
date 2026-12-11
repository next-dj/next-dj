from django.contrib.auth.models import AbstractBaseUser, AnonymousUser
from django.http import Http404, HttpRequest

from access.models import AccessRequest
from next.deps import DObject, current_resolver


@current_resolver().dependency("scope")
def scope(request: HttpRequest) -> AbstractBaseUser | AnonymousUser:
    """Return the visitor, the one value `AccessRequest.objects.visible_to` reads."""
    return request.user


@current_resolver().dependency("filed_request")
def filed_request(access_request: DObject[AccessRequest]) -> AccessRequest:
    """Return the request the URL names once the service filed it, a 404 before."""
    if not access_request.is_filed():
        msg = "No receipt for a request the service did not file."
        raise Http404(msg)
    return access_request
