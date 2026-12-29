import copy
import types
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
from typing import Any, ClassVar, cast

from django import forms as django_forms
from django.contrib import messages
from django.contrib.admin.options import InlineModelAdmin, ModelAdmin
from django.contrib.auth import get_permission_codename, logout
from django.core.exceptions import NON_FIELD_ERRORS, PermissionDenied, ValidationError
from django.db.models import Model, QuerySet
from django.forms.models import BaseInlineFormSet
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect

from next import Depends, action
from next.forms import cleanup_extra_initial, form_spec
from next.partial import Patches, is_partial_request, zone_requested
from shadcn_admin import utils
from shadcn_admin.admin import ParentRowPermissions


_LOG_CHANGE_MESSAGE = "Changed via shadcn-admin form"

QUICK_EDIT_ZONE = "quick-edit"


@dataclass(frozen=True, slots=True)
class AdminFormSpec:
    """Frozen bundle of `(model, ModelAdmin, instance)` shared per request."""

    request: HttpRequest
    app_label: str
    model_name: str
    model: type[Model]
    model_admin: ModelAdmin
    instance: Model | None
    stored: Model | None

    @classmethod
    def resolve(
        cls,
        request: HttpRequest,
        app_label: str,
        model_name: str,
        pk: int | None = None,
    ) -> "AdminFormSpec":
        """Look up `(model, ModelAdmin, instance)` once and freeze them into a spec."""
        if pk is None:
            model, model_admin = utils.resolve_model_admin(app_label, model_name)
            if not model_admin.has_add_permission(request):
                raise PermissionDenied
            instance: Model | None = None
        else:
            model, model_admin, instance = utils.resolve_object_or_404(
                request, app_label, model_name, pk
            )
        return cls(
            request=request,
            app_label=app_label,
            model_name=model_name,
            model=model,
            model_admin=model_admin,
            instance=instance,
            stored=copy.copy(instance),
        )

    @property
    def is_change(self) -> bool:
        """`True` for the change view (`instance` is set), `False` for add."""
        return self.instance is not None

    @property
    def auto_id(self) -> str:
        """Id template namespacing the main form's fields by model.

        A layer opened over another change view would otherwise repeat `id_title`.
        """
        return f"id_{self.model_name}_%s"

    @property
    def changelist_url(self) -> str:
        """URL of the changelist this form returns to on plain Save."""
        return utils.changelist_url(self.app_label, self.model_name)

    @property
    def add_url(self) -> str:
        """URL of the add view (used by Save-and-add-another)."""
        return utils.add_url(self.app_label, self.model_name)

    def change_url(self, obj: Model) -> str:
        """URL of the change view for the just-saved object."""
        return utils.change_url(self.app_label, self.model_name, obj.pk)

    @property
    def delete_url(self) -> str | None:
        """URL of the delete view when this spec carries an instance."""
        if self.instance is None:
            return None
        return utils.delete_url(self.app_label, self.model_name, self.instance.pk)

    @property
    def history_url(self) -> str | None:
        """URL of the history page when this spec carries an instance."""
        if self.instance is None:
            return None
        return utils.history_url(self.app_label, self.model_name, self.instance.pk)


def submitted(form: django_forms.BaseModelForm | None) -> dict[str, Any]:
    """Return the constructor kwargs that bind a form to what `form` was posted.

    Without a `form` nothing was posted, so the kwargs are empty and bind nothing.
    """
    return {} if form is None else {"data": form.data, "files": form.files}


def keep_refusal(
    form: django_forms.BaseModelForm,
    failed: django_forms.BaseModelForm,
    elsewhere: Iterable[str] = (),
) -> None:
    """Carry to the rebuilt `form` what the posted one was refused with.

    Validation reports its own errors again, and those shown `elsewhere` stay there.
    """
    known = {*form.non_field_errors(), *elsewhere}
    if refusal := [text for text in failed.non_field_errors() if text not in known]:
        form.add_error(None, refusal)


def build_inline_formsets(
    spec: AdminFormSpec, form: django_forms.BaseModelForm | None = None
) -> list[BaseInlineFormSet]:
    """Build the inline formsets of the spec, blank or bound to what `form` was posted.

    A formset the POST left out is skipped, a bound one is validated already.
    """
    formsets: list[BaseInlineFormSet] = []
    parent = spec.instance
    for inline in spec.model_admin.get_inline_instances(spec.request, parent):
        formset_cls = inline.get_formset(spec.request, parent)
        prefix = formset_cls.get_default_prefix()
        if form is not None and f"{prefix}-TOTAL_FORMS" not in form.data:
            continue
        fs = formset_cls(**submitted(form), instance=parent, prefix=prefix)
        cleanup_extra_initial(fs)
        fs.is_valid()
        formsets.append(fs)
    return formsets


@dataclass(frozen=True, slots=True)
class RelatedRow:
    """One existing related row, rendered as a keyed `admin:inline_change` form."""

    pk: int
    fields: tuple[Any, ...]
    errors: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class InlineRights:
    """What the `{% has_perm %}` tags of one inline ask, and whether they pass a row."""

    change_perm: str
    add_perm: str
    parent: Model | None
    row_rules: bool


def _perm(verb: str, model: type[Model]) -> str:
    opts = model._meta
    return f"{opts.app_label}.{get_permission_codename(verb, opts)}"


@dataclass(frozen=True, slots=True)
class RelatedSection:
    """One inline's live editing block: keyed rows plus a single add form."""

    token: str
    verbose_name: str
    verbose_name_plural: str
    add_label: str
    rows: tuple[RelatedRow, ...]
    add_fields: tuple[Any, ...]
    add_errors: tuple[str, ...]
    count: int
    rights: InlineRights


class ParentScopedRow(django_forms.BaseModelForm):
    """Row form base that keeps the parent key in scope for the uniqueness checks.

    Without the parent key a duplicate reaches the database as an `IntegrityError`.
    """

    parent_key: ClassVar[str]

    def validate_unique(self) -> None:
        """Check uniqueness and constraints with the key the row form never posts."""
        valid = set(self.fields) - set(self.errors)
        exclude = {
            field.name
            for field in self.instance._meta.fields
            if field.name not in valid and field.name != self.parent_key
        }
        checks = (self.instance.validate_unique, self.instance.validate_constraints)
        for check in checks:
            try:
                check(exclude=exclude)
            except ValidationError as error:
                self._report(error)

    def _report(self, error: ValidationError) -> None:
        """Add what a model check found, once, under its field or the whole form."""
        for name, found in error.message_dict.items():
            field = name if name in self.fields else None
            known = self.errors.get(field or NON_FIELD_ERRORS, [])
            fresh = [message for message in found if message not in known]
            if fresh:
                self.add_error(field, fresh)


class InlineErrors(django_forms.BaseModelForm):
    """Main form base that reports the errors of its inline formsets as its own."""

    admin_spec: ClassVar[AdminFormSpec]
    row_errors: tuple[str, ...] = ()

    def clean(self) -> dict[str, Any] | None:
        """Fail the form when a posted inline formset does not validate."""
        cleaned = super().clean()
        errors: list[ValidationError] = []
        for fs in build_inline_formsets(self.admin_spec, self):
            if not fs.is_valid():
                for inline_form in fs.forms:
                    for field_errors in inline_form.errors.values():
                        errors.extend(field_errors)
                errors.extend(fs.non_form_errors())
        if errors:
            self.row_errors = tuple(errors)
            raise ValidationError(errors)
        return cleaned


def _derive(
    name: str, *bases: type[django_forms.BaseModelForm], **attrs: object
) -> type[django_forms.ModelForm]:
    """Create the `ModelForm` class `name` over `bases`, as `modelform_factory` does.

    The bases exist only per request, so the class is built at runtime and cast once.
    """
    built = types.new_class(name, bases, exec_body=lambda body: body.update(attrs))
    return cast("type[django_forms.ModelForm]", built)


BoundForm = tuple[type[django_forms.ModelForm], dict[str, Any]]


@dataclass(frozen=True)
class AdminInlineSpec:
    """One inline of a parent admin, with the helpers its keyed row forms need."""

    spec: AdminFormSpec
    inline: InlineModelAdmin

    @classmethod
    def resolve(cls, spec: AdminFormSpec, token: str) -> "AdminInlineSpec":
        """Wrap the inline whose child model matches `token`, or 404."""
        for inline_cls in spec.model_admin.inlines:
            inline = inline_cls(spec.model_admin.model, spec.model_admin.admin_site)
            if inline.model._meta.model_name == token:
                return cls(spec, inline)
        msg = f"No inline {token!r} on {spec.app_label}.{spec.model_name}."
        raise Http404(msg)

    @classmethod
    def for_request(cls, spec: AdminFormSpec) -> "AdminInlineSpec":
        """Resolve by the POST `_inline` token, or the first inline on a render."""
        token = spec.request.POST.get("_inline", "")
        if token:
            return cls.resolve(spec, token)
        inlines = spec.model_admin.get_inline_instances(spec.request, spec.instance)
        if not inlines:
            msg = f"No inlines on {spec.app_label}.{spec.model_name}."
            raise Http404(msg)
        return cls(spec, inlines[0])

    @classmethod
    def build_sections(
        cls, spec: AdminFormSpec, failed: ParentScopedRow | None = None
    ) -> list[RelatedSection]:
        """Live editing blocks of the change view, `failed` shown in its own place."""
        return [
            cls(spec, inline).section(failed)
            for inline in spec.model_admin.get_inline_instances(
                spec.request, spec.instance
            )
        ]

    @property
    def token(self) -> str:
        """The child model's name, the `_inline` discriminator on the wire."""
        return self.inline.model._meta.model_name

    @cached_property
    def _formset(self) -> type[BaseInlineFormSet]:
        """Build this inline's formset class once, since a render reads it per row."""
        return self.inline.get_formset(self.spec.request, self.spec.instance)

    @property
    def fk_name(self) -> str:
        """Name of the foreign key tying a child back to the parent."""
        return self._formset.fk.name

    def children(self) -> QuerySet[Model]:
        """Return the existing related rows under the parent."""
        return self.inline.model._default_manager.filter(
            **{self.fk_name: self.spec.instance}
        )

    def object(self) -> Model | None:
        """Return the row named by `_inline_pk`, None if unnamed, 404 if missing."""
        pk = self.spec.request.POST.get("_inline_pk")
        if not pk:
            return None
        obj = self.children().filter(pk=pk).first()
        if obj is None:
            msg = f"No {self.token} row {pk!r} under this parent."
            raise Http404(msg)
        return obj

    def blank(self) -> Model:
        """Return a new, unsaved child already tied to the parent."""
        return self.inline.model(**{self.fk_name: self.spec.instance})

    @cached_property
    def row_form(self) -> type[django_forms.ModelForm]:
        """Row `ModelForm` for this inline, rendered and dispatched alike."""
        base = self._formset.form
        return _derive(base.__name__, ParentScopedRow, base, parent_key=self.fk_name)

    def bound(self, instance: Model | None) -> BoundForm:
        """Return the row form with the constructor kwargs that bind `instance`."""
        return self.row_form, {"instance": instance}

    @property
    def rights(self) -> InlineRights:
        """Name the permissions this inline's hooks ask, row-level for parent rules."""
        if isinstance(self.inline, ParentRowPermissions):
            perm = _perm("change", self.inline.parent_model)
            return InlineRights(perm, perm, self.spec.instance, row_rules=True)
        return InlineRights(
            _perm("change", self.inline.model),
            _perm("add", self.inline.model),
            self.spec.instance,
            row_rules=False,
        )

    def has_change_permission(self) -> bool:
        """Return whether the request may edit this inline's rows."""
        return self.inline.has_change_permission(self.spec.request, self.spec.instance)

    def has_add_permission(self) -> bool:
        """Return whether the request may add a row to this inline."""
        return self.inline.has_add_permission(self.spec.request, self.spec.instance)

    def _auto_id(self, instance: Model) -> str:
        """Return the id template that keeps every row's `id_title` unique.

        A `prefix=` would change the posted field names the handlers read.
        """
        suffix = instance.pk if instance.pk is not None else "add"
        return f"id_{self.token}_{suffix}_%s"

    def _bind(
        self, instance: Model, failed: ParentScopedRow | None
    ) -> django_forms.ModelForm:
        """Build the row form of `instance`, bound when `failed` edits that same row."""
        edited = None if failed is None else failed.instance
        ours = isinstance(edited, self.inline.model) and edited.pk == instance.pk
        form = self.row_form(
            **submitted(failed if ours else None),
            instance=instance,
            auto_id=self._auto_id(instance),
        )
        if ours:
            keep_refusal(form, failed)
        return form

    def row(self, obj: Model, failed: ParentScopedRow | None = None) -> RelatedRow:
        """Build the editing row of one child, with what `failed` posted for it."""
        spec = form_spec(self._bind(obj, failed))
        return RelatedRow(
            pk=obj.pk, fields=spec.sections[0].fields, errors=spec.non_field_errors
        )

    def section(self, failed: ParentScopedRow | None) -> RelatedSection:
        """Build the editing block of this inline, its add form beside the rows."""
        rows = tuple(self.row(obj, failed) for obj in self.children())
        add_spec = form_spec(self._bind(self.blank(), failed))
        verbose = str(self.inline.model._meta.verbose_name)
        return RelatedSection(
            token=self.token,
            verbose_name=verbose,
            verbose_name_plural=str(self.inline.model._meta.verbose_name_plural),
            add_label=f"Add {verbose}",
            rows=rows,
            add_fields=add_spec.sections[0].fields,
            add_errors=add_spec.non_field_errors,
            count=len(rows),
            rights=self.rights,
        )


def _main_form(spec: AdminFormSpec) -> BoundForm:
    """Return the form of the model admin, bound to the instance of the spec.

    `InlineErrors` goes over `ModelAdmin.get_form`, so inline errors fail the form.
    """
    base = spec.model_admin.get_form(spec.request, spec.instance, change=spec.is_change)
    form = _derive(f"Admin{base.__name__}", InlineErrors, base, admin_spec=spec)
    return form, {"instance": spec.instance}


def admin_add_form_factory(
    admin_spec: AdminFormSpec = Depends("admin_spec"),
) -> BoundForm:
    """Per-request form class for the add view."""
    return _main_form(admin_spec)


def admin_change_form_factory(
    admin_spec: AdminFormSpec = Depends("admin_spec"),
) -> BoundForm:
    """Per-request form class for the change view."""
    return _main_form(admin_spec)


def _persist(
    form: django_forms.ModelForm, spec: AdminFormSpec, *, change: bool
) -> tuple[Model, str]:
    obj = form.save(commit=False)
    formsets = build_inline_formsets(spec, form)
    spec.model_admin.save_model(spec.request, obj, form, change=change)
    form.save_m2m()
    for fs in formsets:
        fs.instance = obj
        fs.save()
    if change:
        spec.model_admin.log_change(spec.request, obj, _LOG_CHANGE_MESSAGE)
    else:
        spec.model_admin.log_addition(spec.request, obj, [{"added": {}}])
    verb = "updated" if change else "added"
    return obj, f"The {spec.model._meta.verbose_name} {obj} was {verb} successfully."


def _redirect_after_save(spec: AdminFormSpec, obj: Model) -> HttpResponseRedirect:
    post = spec.request.POST
    if "_save_continue" in post:
        return HttpResponseRedirect(spec.change_url(obj))
    if "_save_addanother" in post:
        return HttpResponseRedirect(spec.add_url)
    return HttpResponseRedirect(spec.changelist_url)


@action("admin:add", form_class=admin_add_form_factory, login_required=True)
def handle_add(
    form: django_forms.ModelForm, spec: AdminFormSpec = Depends("admin_spec")
) -> HttpResponse:
    """Save a new object and its inline formsets, then redirect.

    `AdminFormSpec.resolve` has already refused a user without the add right.
    """
    obj, message = _persist(form, spec, change=False)
    messages.success(spec.request, message)
    return _redirect_after_save(spec, obj)


@action("admin:change", form_class=admin_change_form_factory, login_required=True)
def handle_change(
    form: django_forms.ModelForm, spec: AdminFormSpec = Depends("admin_spec")
) -> HttpResponse:
    """Persist main form and inline formsets via `ModelAdmin.save_model`.

    A quick editor save closes it as accepted, so its opener refreshes the list.
    """
    if not spec.model_admin.has_change_permission(spec.request, spec.stored):
        raise PermissionDenied
    obj, message = _persist(form, spec, change=True)
    if zone_requested(spec.request, QUICK_EDIT_ZONE):
        return (
            Patches(spec.request)
            .layer_close(result={"pk": obj.pk})
            .toast(message, variant="success")
            .response()
        )
    messages.success(spec.request, message)
    return _redirect_after_save(spec, obj)


@action("admin:discard", login_required=True)
def handle_discard(request: HttpRequest) -> HttpResponse:
    """Dismiss the editor layer as a rejection so accept side effects are skipped."""
    if not is_partial_request(request):
        return HttpResponseRedirect(utils.dashboard_url())
    return Patches(request).layer_close(dismiss="discarded").response()


@action("admin:logout", login_required=True)
def admin_logout(request: HttpRequest) -> HttpResponse:
    """Log the user out and land on the signed-out page."""
    logout(request)
    return HttpResponseRedirect(utils.logout_url())
