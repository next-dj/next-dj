from typing import Any

from django import forms as django_forms
from django.core.exceptions import ValidationError
from django.dispatch import receiver
from django.http import HttpRequest

from admin_audit.models import AdminActivityLog
from next.forms.signals import action_dispatched, action_refused


_ACTION_TO_KIND = {
    "admin:add": AdminActivityLog.ACTION_ADD,
    "admin:change": AdminActivityLog.ACTION_CHANGE,
    "admin:delete": AdminActivityLog.ACTION_DELETE,
    "admin:bulk_action": AdminActivityLog.ACTION_BULK,
}


def _record(
    action_name: str,
    request: HttpRequest,
    form: django_forms.BaseForm | None,
    url_kwargs: dict[str, Any],
    **outcome: object,
) -> None:
    """Append one `AdminActivityLog` row when `action_name` is an admin action."""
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
        **outcome,
    )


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
    """Log every dispatched admin action with the status it answered."""
    _record(action_name, request, form, url_kwargs, response_status=response_status)


@receiver(action_refused)
def log_admin_refusal(
    *,
    action_name: str,
    request: HttpRequest,
    form: django_forms.BaseForm | None,
    url_kwargs: dict[str, Any],
    error: ValidationError,
    **_: object,
) -> None:
    """Log an admin action that turned a valid form down, with the reason it gave."""
    reason = " ".join(error.messages)[:200]
    _record(action_name, request, form, url_kwargs, refusal=reason)
