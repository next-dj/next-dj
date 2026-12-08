from typing import Any

from django import forms as django_forms
from django.dispatch import receiver
from django.http import HttpRequest

from admin_audit.models import AdminActivityLog
from next.forms.signals import action_dispatched


_ACTION_TO_KIND = {
    "admin:add": AdminActivityLog.ACTION_ADD,
    "admin:change": AdminActivityLog.ACTION_CHANGE,
    "admin:delete": AdminActivityLog.ACTION_DELETE,
    "admin:bulk_action": AdminActivityLog.ACTION_BULK,
}


@receiver(action_dispatched)
def log_admin_action(
    *,
    action_name: str,
    request: HttpRequest,
    form: django_forms.BaseForm | None,
    url_kwargs: dict[str, Any],
    response_status: int,
    **_: object,
) -> None:
    """Append one `AdminActivityLog` row for every dispatched admin action."""
    kind = _ACTION_TO_KIND.get(action_name)
    if kind is None:
        return
    instance = getattr(form, "instance", None)
    AdminActivityLog.objects.create(
        user=request.user,
        action=kind,
        app_label=str(url_kwargs.get("app_label", "")),
        model_name=str(url_kwargs.get("model_name", "")),
        object_repr="" if instance is None else str(instance)[:200],
        response_status=response_status,
    )
