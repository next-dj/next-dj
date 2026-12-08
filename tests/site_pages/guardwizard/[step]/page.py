from typing import ClassVar

from django import forms
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponseRedirect

from next.forms import Form, FormWizard
from next.pages import context


@context("sealed", guard=True)
def sealed(step: str) -> bool:
    """Refuse every visitor of the sealed step, a guard step each entry runs."""
    if step == "sealed":
        raise PermissionDenied
    return False


@context("seal_note")
def seal_note() -> str:
    """Provide the value the sealed step's zone must never hand out."""
    return "sealed-note"


class OpenStep(Form):
    """First step of the guarded wizard, served to every visitor."""

    name = forms.CharField(max_length=100)


class SealedStep(Form):
    """Second step of the guarded wizard, behind the step page's own guard."""

    seal = forms.CharField(max_length=100)


class SealedWizard(FormWizard):
    """Two-step wizard whose second step page refuses to serve itself."""

    class Meta:
        """Two ordered steps routed through the step URL segment."""

        steps: ClassVar = [("open", OpenStep), ("sealed", SealedStep)]
        url_param = "step"

    def done(self, request: HttpRequest, cleaned_data: dict) -> HttpResponseRedirect:
        """Finish the wizard with a redirect to a thank-you page."""
        return HttpResponseRedirect("/thanks/")
