from django import forms as django_forms
from django.http import HttpRequest

from next.forms import ComponentCheckboxInput


POLICY_FIELD = "policy_acknowledged"
EXPIRY_CHOICES = ((7, "7 days"), (14, "14 days"), (30, "30 days"), (90, "90 days"))


class AcknowledgedStep(django_forms.Form):
    """Base step that carries the retention acknowledgement on every wizard step.

    The acknowledgement is a real field, so a bound blur morph replays the tick sent.
    """

    policy_acknowledged = django_forms.BooleanField(
        required=False, initial=True, widget=ComponentCheckboxInput("switch")
    )

    @classmethod
    def is_acknowledged(cls, request: HttpRequest) -> bool:
        """Read the tick off a POST the way binding the field would read it."""
        widget = cls.base_fields[POLICY_FIELD].widget
        return bool(
            widget.value_from_datadict(request.POST, request.FILES, POLICY_FIELD)
        )
