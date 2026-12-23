from admin_audit.models import AdminActivityLog
from django.http import HttpRequest

from next import component


component.defer("load")


@component.context("totals")
def totals(request: HttpRequest) -> list[dict[str, str | int]]:
    """Return each action with the entries it wrote, read on the block's own request."""
    return list(AdminActivityLog.objects.visible_to(request.user).by_action())
