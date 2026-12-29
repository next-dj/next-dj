"""Shaping of a validate-only pass into a form morph envelope."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from next.forms.dispatch.effects import announce
from next.forms.dispatch.responses import ActionOutcome, ActionOutcomeKind
from next.forms.formsets import error_message_count
from next.forms.rendering import forget_edited
from next.partial.manager import partial_backend_manager
from next.partial.patches import Patches
from next.partial.signals import field_validated

from .csrf import csrf_rotated, stamp_csrf
from .morph import morph_form
from .responses import envelope_response
from .scrub import form_meta, scrub_errors, validate_targets
from .targets import origin_target


if TYPE_CHECKING:
    from django import forms as django_forms
    from django.forms import BaseForm, BaseFormSet
    from django.http import HttpRequest, HttpResponse

    from next.forms.backends import FormActionBackend
    from next.forms.wizard import FormWizard
    from next.partial.headers import PartialIntent


@dataclass(frozen=True, slots=True)
class ActionRef:
    """The registry identity of the action a validate pass shapes."""

    action_name: str
    uid: str


def shape_validate(
    backend: "FormActionBackend",
    request: "HttpRequest",
    form: "BaseForm | BaseFormSet[BaseForm]",
    intent: "PartialIntent",
    action: ActionRef,
    *,
    wizard: "FormWizard | None" = None,
) -> "HttpResponse":
    """Shape a validate-only pass as a form morph envelope.

    The origin page and both action layers already authorized it.
    """
    rotated = csrf_rotated(request)
    form.is_valid()
    forget_edited(request, form)
    requested = validate_targets(form, intent.validate_fields)
    scrub_errors(form, requested)

    page_path, url_kwargs = origin_target(request)
    outcome = ActionOutcome(
        kind=ActionOutcomeKind.INVALID,
        action_name=action.action_name,
        uid=action.uid,
        form=cast("django_forms.Form", form),
        url_kwargs=url_kwargs,
        wizard=wizard,
    )
    patches = Patches(request)
    morph_form(backend, request, outcome, page_path, patches, checking=True)
    patches.set_form(form_meta(action.uid, form))
    stamp_csrf(request, patches, rotated=rotated)
    _emit_field_validated(request, action, requested, form)
    return envelope_response(patches)


def _emit_field_validated(
    request: "HttpRequest",
    action: ActionRef,
    requested: frozenset[str],
    form: "BaseForm | BaseFormSet[BaseForm]",
) -> None:
    """Announce a validated pass, counting the errors only for a listener."""
    sender = type(partial_backend_manager.get())
    if not field_validated.has_listeners(sender):
        return
    announce(
        field_validated,
        sender,
        action_name=action.action_name,
        uid=action.uid,
        request=request,
        field_names=tuple(sorted(requested)),
        error_count=error_message_count(form),
    )
