from typing import Any, ClassVar

from access.backends import note_filing
from access.forms import EXPIRY_CHOICES, POLICY_FIELD, AcknowledgedStep
from access.models import AccessRequest
from access.services import create_access_request
from django import forms as django_forms
from django.http import HttpRequest, HttpResponse

from next import page
from next.forms import (
    ComponentRadioSelect,
    ComponentWidget,
    FormWizard,
    PermissionOutcome,
)
from next.pages import MetadataDict
from next.partial import Patches, PatchResponse, in_layer, partial_intent
from next.urls import page_reverse, with_query


metadata: MetadataDict = {"title": "Request access", "robots": {"index": False}}

page.public()


class IdentityStep(AcknowledgedStep, django_forms.ModelForm):
    """First wizard step capturing who is asking for access."""

    class Meta:
        model = AccessRequest
        fields: ClassVar = ["full_name", "email", "team"]
        widgets: ClassVar = {
            "full_name": ComponentWidget("input"),
            "email": ComponentWidget("input", type="email"),
            "team": ComponentWidget("input"),
        }


class ScopeStep(AcknowledgedStep, django_forms.ModelForm):
    """Second wizard step capturing what access is requested and for how long."""

    expires_in_days = django_forms.TypedChoiceField(
        choices=EXPIRY_CHOICES, coerce=int, widget=ComponentRadioSelect("segmented")
    )

    class Meta:
        model = AccessRequest
        fields: ClassVar = ["project_slug", "reason", "expires_in_days"]
        widgets: ClassVar = {
            "project_slug": ComponentWidget("input"),
            "reason": ComponentWidget("textarea", rows=4),
        }


class ApprovalStep(AcknowledgedStep, django_forms.ModelForm):
    """Final wizard step naming who approves the merged request."""

    class Meta:
        model = AccessRequest
        fields: ClassVar = ["approver_email"]
        widgets: ClassVar = {"approver_email": ComponentWidget("input", type="email")}


class AccessRequestWizard(FormWizard):
    """Three-step access-request wizard with cache-backed step drafts."""

    class Meta:
        steps: ClassVar = [
            ("identity", IdentityStep),
            ("scope", ScopeStep),
            ("approval", ApprovalStep),
        ]
        url_param = "step"
        shared_fields = POLICY_FIELD
        push_steps = True

    @classmethod
    def check_permissions(cls, request: HttpRequest) -> PermissionOutcome:
        """Deny a binding step POST that omits the retention acknowledgement.

        A blur-validation probe checking one field is let through unacknowledged.
        """
        if partial_intent(request).validate_fields:
            return True
        return AcknowledgedStep.is_acknowledged(request)

    def done(
        self, request: HttpRequest, cleaned_data: dict[str, Any]
    ) -> PatchResponse | HttpResponse:
        """File the request, name it for the audit row, and leave the wizard.

        A `ValidationError` of the service re-renders the last step, drafts kept.
        """
        fields = {k: v for k, v in cleaned_data.items() if k != POLICY_FIELD}
        access_request = create_access_request(**fields)
        note_filing(request, access_request, pass_id=self.pass_id)
        url = page_reverse(
            "request/[int:access_request]/audit", access_request=access_request.pk
        )
        trail = with_query(url, just=1)
        patches = Patches(request)
        if in_layer(request):
            patches.layer_close(result={"id": access_request.pk})
        else:
            patches.redirect(trail)
        patches.toast("Access request submitted", variant="success")
        return patches.response(fallback=trail)
