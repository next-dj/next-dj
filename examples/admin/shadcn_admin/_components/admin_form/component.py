import copy
from typing import Any

from django.contrib.auth import get_permission_codename
from django.forms import ModelForm
from shadcn_admin.admin import RowPermissionAdmin
from shadcn_admin.forms import (
    QUICK_EDIT_ZONE,
    AdminFormSpec,
    AdminInlineSpec,
    InlineErrors,
    ParentScopedRow,
    build_inline_formsets,
    submitted,
)

from next import Depends, component
from next.forms import DForm, form_spec, formset_spec


def keep_refusal(form: ModelForm, failed: InlineErrors) -> None:
    """Carry to the rebuilt `form` what a handler refused the posted one with.

    Validation reports its own errors again, and a row error stays on its row.
    """
    known = {*form.non_field_errors(), *failed.row_errors}
    if refusal := [text for text in failed.non_field_errors() if text not in known]:
        form.add_error(None, refusal)


@component.context("form_state")
def form_state(
    zone: str,
    spec: AdminFormSpec = Depends("admin_spec"),
    pk: int | None = None,
    failed: DForm[InlineErrors] = None,
    failed_row: DForm[ParentScopedRow] = None,
) -> dict[str, Any]:
    """Build the add/change context, a re-render with what the failed form was posted.

    `zone` is the zone the editor lives in, which its form posts as its target.
    """
    quick = zone == QUICK_EDIT_ZONE
    form_cls = spec.model_admin.get_form(
        spec.request, spec.stored, change=spec.is_change
    )
    form = form_cls(
        **submitted(failed), instance=copy.copy(spec.stored), auto_id=spec.auto_id
    )
    if failed is not None:
        keep_refusal(form, failed)
    fieldsets = spec.model_admin.get_fieldsets(spec.request, spec.stored)
    opts = spec.model._meta
    row_rules = isinstance(spec.model_admin, RowPermissionAdmin)
    if spec.is_change and row_rules:
        object_links = spec.model_admin.get_object_links(spec.request, spec.stored)
    else:
        object_links = []
    if quick:
        inlines: list[Any] = []
        related_sections = []
    elif spec.is_change:
        inlines = []
        related_sections = AdminInlineSpec.build_sections(spec, failed_row)
    else:
        inlines = [formset_spec(fs) for fs in build_inline_formsets(spec, failed)]
        related_sections = []
    return {
        "app_label": spec.app_label,
        "model_name": spec.model_name,
        "pk": pk,
        "zone": zone,
        "quick": quick,
        "is_change": spec.is_change,
        "instance": spec.stored,
        "row_rules": row_rules,
        "object_links": object_links,
        "change_perm": f"{opts.app_label}.{get_permission_codename('change', opts)}",
        "delete_perm": f"{opts.app_label}.{get_permission_codename('delete', opts)}",
        "verbose_name": str(spec.model._meta.verbose_name),
        "form": form,
        "form_spec": form_spec(form, fieldsets=fieldsets),
        "inlines": inlines,
        "related_sections": related_sections,
        "action_name": "admin:change" if spec.is_change else "admin:add",
        "title": "Quick edit" if quick else "Edit" if spec.is_change else "Add",
        "changelist_url": spec.changelist_url,
        "delete_url": spec.delete_url,
        "history_url": spec.history_url,
    }
