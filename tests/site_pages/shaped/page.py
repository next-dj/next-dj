from django import forms
from django.core.exceptions import BadRequest, PermissionDenied
from django.http import HttpRequest, HttpResponse

from next.forms import Form
from next.pages import context


@context("shape", guard=True)
def shape(request: HttpRequest) -> str:
    """Admit only a GET of the page URL that carries an open token."""
    if request.method != "GET" or request.path != "/shaped/" or request.body:
        raise BadRequest
    if request.GET.get("token") != "open":
        raise PermissionDenied
    return "open"


@context("secret")
def secret() -> str:
    """Provide the value a refused visitor must never receive."""
    return "classified"


class ShapedNoteForm(Form):
    """Form hosted by the shape-guarded page, submitted from its zone."""

    note = forms.CharField(max_length=10)

    def on_valid(self, request: HttpRequest) -> HttpResponse | None:
        """Accept the note and fall back to the origin re-render."""
        return None
