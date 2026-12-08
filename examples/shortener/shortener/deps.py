from django.contrib.auth.models import AbstractBaseUser, AnonymousUser
from django.http import HttpRequest

from next.deps import current_resolver


@current_resolver().dependency("scope")
def scope(request: HttpRequest) -> AbstractBaseUser | AnonymousUser:
    """Return the visitor, the one value `Link.objects.visible_to` could narrow by."""
    return request.user
