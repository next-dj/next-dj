from django import forms
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse

from next.forms import Form
from next.pages import context


@context("member", guard=True)
def member(request: HttpRequest) -> bool:
    """Refuse an anonymous visitor, a guard step every entry of the page runs."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        raise PermissionDenied
    return True


@context("secret")
def secret() -> str:
    """Provide the value a denied visitor must never receive."""
    return "classified"


class GuardedNoteForm(Form):
    """Form hosted by the guarded page, submitted from the guarded zone."""

    note = forms.CharField(max_length=10)

    def on_valid(self, request: HttpRequest) -> HttpResponse | None:
        """Accept the note and fall back to the origin re-render."""
        return None
