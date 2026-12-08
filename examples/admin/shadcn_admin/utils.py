from django.apps import apps
from django.contrib import admin
from django.contrib.admin.exceptions import NotRegistered
from django.contrib.admin.options import ModelAdmin
from django.core.exceptions import PermissionDenied
from django.db.models import Model
from django.http import Http404, HttpRequest
from django.utils.http import url_has_allowed_host_and_scheme

from next.urls import page_reverse


def resolve_model_admin(
    app_label: str, model_name: str
) -> tuple[type[Model], ModelAdmin]:
    """Return `(model, ModelAdmin)` registered on `admin.site`, or 404."""
    try:
        model = apps.get_model(app_label, model_name)
    except LookupError as exc:
        msg = str(exc)
        raise Http404(msg) from exc
    try:
        model_admin = admin.site.get_model_admin(model)
    except NotRegistered as exc:
        msg = f"Model {app_label}.{model_name} is not registered with admin."
        raise Http404(msg) from exc
    return model, model_admin


def resolve_object_or_404(
    request: HttpRequest, app_label: str, model_name: str, pk: int
) -> tuple[type[Model], ModelAdmin, Model]:
    """Fetch the object the user may view, 404 when it is missing, 403 when hidden."""
    model, model_admin = resolve_model_admin(app_label, model_name)
    obj = model_admin.get_object(request, pk)
    if obj is None:
        msg = f"Object {app_label}.{model_name} with pk={pk} not found."
        raise Http404(msg)
    if not model_admin.has_view_or_change_permission(request, obj):
        raise PermissionDenied
    return model, model_admin, obj


def dashboard_url() -> str:
    """URL of the admin dashboard (`/admin/`)."""
    return page_reverse()


def safe_next_url(request: HttpRequest, candidate: str | None) -> str:
    """Return `candidate` when it stays on this host, the dashboard otherwise."""
    if candidate and url_has_allowed_host_and_scheme(
        candidate, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return candidate
    return dashboard_url()


def logout_url() -> str:
    """URL of the signed-out page."""
    return page_reverse("logout")


def changelist_url(app_label: str, model_name: str) -> str:
    """URL of the changelist page for one model."""
    return page_reverse(
        "[str:app_label]/[str:model_name]", app_label=app_label, model_name=model_name
    )


def add_url(app_label: str, model_name: str) -> str:
    """URL of the add view for one model."""
    return page_reverse(
        "[str:app_label]/[str:model_name]/add",
        app_label=app_label,
        model_name=model_name,
    )


def change_url(app_label: str, model_name: str, pk: int | str) -> str:
    """URL of the change view for one model instance."""
    return page_reverse(
        "[str:app_label]/[str:model_name]/[int:pk]/change",
        app_label=app_label,
        model_name=model_name,
        pk=pk,
    )


def delete_url(app_label: str, model_name: str, pk: int | str) -> str:
    """URL of the delete confirmation view for one model instance."""
    return page_reverse(
        "[str:app_label]/[str:model_name]/[int:pk]/delete",
        app_label=app_label,
        model_name=model_name,
        pk=pk,
    )


def history_url(app_label: str, model_name: str, pk: int | str) -> str:
    """URL of the history page for one model instance."""
    return page_reverse(
        "[str:app_label]/[str:model_name]/[int:pk]/history",
        app_label=app_label,
        model_name=model_name,
        pk=pk,
    )
