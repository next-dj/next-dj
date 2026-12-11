from pathlib import Path

from django import forms as django_forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Model
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from next_dj_examples_shared.fragments import render_fragment
from shadcn_admin import utils
from shadcn_admin.forms import AdminFormSpec, AdminInlineSpec, BoundForm

from next import Depends, action
from next.partial import Patches, is_partial_request


TEMPLATE = Path(__file__).parent / "template.djx"


def inline_change_form_factory(
    admin_spec: AdminFormSpec = Depends("admin_spec"),
) -> BoundForm:
    """Row form editing the inline row named by the POST, blank on a render."""
    inline = AdminInlineSpec.for_request(admin_spec)
    child = inline.object() if admin_spec.request.method == "POST" else None
    return inline.bound(child)


def inline_add_form_factory(
    admin_spec: AdminFormSpec = Depends("admin_spec"),
) -> BoundForm:
    """Row form creating a new inline row under the parent."""
    inline = AdminInlineSpec.for_request(admin_spec)
    return inline.bound(inline.blank())


def render_inline_row(inline: AdminInlineSpec, obj: Model) -> str:
    """Render one clean keyed inline row form for a replace patch.

    The template beside this module is the anchor, so `inline_row` resolves as here.
    """
    return render_fragment(
        "inline_row",
        TEMPLATE,
        inline.spec.request,
        row=inline.row(obj, None),
        token=inline.token,
        rights=inline.rights,
    )


def count_badge(inline: AdminInlineSpec) -> str:
    """Render the live row-count text for an inner patch into the badge."""
    return f"{inline.children().count()} saved"


def flash_save(spec: AdminFormSpec, obj: Model, *, verb: str) -> None:
    """Queue the success message of one saved inline row."""
    messages.success(
        spec.request, f"The {obj._meta.verbose_name} was {verb} successfully."
    )


@action(
    "admin:inline_change", form_class=inline_change_form_factory, login_required=True
)
def handle_inline_change(
    request: HttpRequest,
    form: django_forms.ModelForm,
    spec: AdminFormSpec = Depends("admin_spec"),
) -> HttpResponse:
    """Save one edited inline row and swap it in place for the new values.

    A live runtime swaps in the saved values and refreshes the row-count badge in place.
    """
    inline = AdminInlineSpec.for_request(spec)
    if not inline.has_change_permission():
        raise PermissionDenied
    obj = form.save()
    flash_save(spec, obj, verb="updated")
    if not is_partial_request(request):
        return HttpResponseRedirect(spec.change_url(spec.instance))
    return (
        Patches(request)
        .replace(
            {"css": f'form[data-next-key="{obj.pk}"]'}, render_inline_row(inline, obj)
        )
        .inner({"css": f'[data-inline-count="{inline.token}"]'}, count_badge(inline))
        .response()
    )


@action("admin:inline_add", form_class=inline_add_form_factory, login_required=True)
def handle_inline_add(
    request: HttpRequest,
    form: django_forms.ModelForm,
    spec: AdminFormSpec = Depends("admin_spec"),
) -> HttpResponse:
    """Create one inline row, open its editor in a layer and refresh the row count."""
    inline = AdminInlineSpec.for_request(spec)
    if not inline.has_add_permission():
        raise PermissionDenied
    obj = form.save()
    flash_save(spec, obj, verb="added")
    if not is_partial_request(request):
        return HttpResponseRedirect(spec.change_url(spec.instance))
    child_meta = inline.inline.model._meta
    child_change_url = utils.change_url(
        child_meta.app_label, child_meta.model_name, obj.pk
    )
    return (
        Patches(request)
        .layer_open(href=child_change_url, zone="record")
        .inner({"css": f'[data-inline-count="{inline.token}"]'}, count_badge(inline))
        .response()
    )
