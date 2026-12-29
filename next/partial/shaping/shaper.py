"""The default response shaper, answering partial form requests with patch envelopes."""

from typing import TYPE_CHECKING, override

from next.forms.backends import ResponseShaper
from next.partial.headers import partial_intent
from next.partial.patches import Patches

from .csrf import csrf_rotated
from .outcomes import shape_partial
from .responses import envelope_response
from .validate import ActionRef, shape_validate


if TYPE_CHECKING:
    from django.forms import BaseForm, BaseFormSet
    from django.http import HttpRequest, HttpResponse, HttpResponseBase

    from next.forms.backends import FormActionBackend
    from next.forms.dispatch.responses import ActionOutcome
    from next.forms.wizard import FormWizard


class FormShaper(ResponseShaper):
    """Shapes a partial form request into a patch envelope, a plain one never."""

    @override
    def shape(
        self,
        backend: "FormActionBackend",
        request: "HttpRequest",
        outcome: "ActionOutcome",
    ) -> "HttpResponseBase | None":
        """Return the envelope for one outcome of a partial request."""
        if not self.partial(request):
            return None
        return shape_partial(backend, request, outcome)

    @override
    def partial(self, request: "HttpRequest") -> bool:
        """Whether the client runtime sent the request."""
        return partial_intent(request).partial

    @override
    def validating(self, request: "HttpRequest") -> bool:
        """Whether the request names fields to validate."""
        return bool(partial_intent(request).validate_fields)

    @override
    def validate(
        self,
        backend: "FormActionBackend",
        request: "HttpRequest",
        form: "BaseForm | BaseFormSet[BaseForm] | None",
        *,
        action_name: str,
        uid: str,
        wizard: "FormWizard | None",
    ) -> "HttpResponse":
        """Return the envelope that morphs the form with the errors of those fields.

        An action without a form gets an envelope that changes nothing.
        """
        if form is None:
            return envelope_response(
                Patches(request), request=request, rotated=csrf_rotated(request)
            )
        return shape_validate(
            backend,
            request,
            form,
            partial_intent(request),
            ActionRef(action_name=action_name, uid=uid),
            wizard=wizard,
        )


__all__ = ["FormShaper"]
